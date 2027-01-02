# 与你的记忆相伴（CTM）技术设计

| 项目 | 内容 |
| --- | --- |
| 文档编号 | TDD-CTM-001 |
| 版本 | **v0.9.2-preview.49**（2027-01-02） |
| 状态 | 已实现；预览线（`preview` 分支），未发布市场 |
| 目标平台 | AstrBot `>= 4.26`，Python 3.10+ |
| 数据库 | SQLite，schema v7；当前 19 张表（含 `sqlite_sequence`） |
| 配置分组 | 14 组：`basic / memory / longterm / topic / intent / character / proactive / expression / evl / relationship / injection / adapter / observability / persona` |
| 参考 | `MEMORY_UPGRADE_PLAN.md`（生命周期/召回/一致性/证据/面板已实施） |

### 变更记录

| 版本 | 变更 |
| --- | --- |
| v0.2 | 首版架构：话题栈 + 软边界 + 统一注入 + 长期记忆 + 关系 |
| v0.4–v0.8 | 消息聚合、长短期记忆、TopicJudge、适配器、面板与自检、市场审查修正 |
| v0.9.0-preview | M1 角色状态 / M2 主动行为 / M3 表达编排 / M4 策略可视化 / M5 拓展注册 / M6 平台能力；登录页与同行小屋 |
| v0.9.0-preview.31–33 | 记忆模块化、人格状态层 L/M/S、proactive 场景渲染 |
| v0.9.2-preview.34–37 | 异步人格抽取、M/S 来源分流、人格就寝决策与除夕/跨年规则、长期记忆特殊日例外 |
| v0.9.2-preview.38–40 | 单滑块情绪、角色健康（只跟角色自身）、同行小屋/同行空间角色面板 |
| v0.9.2-preview.41–42 | 多会话共享记忆、设置页共享列表、旧记忆迁移 |
| v0.9.2-preview.43–46 | 主动消息激活修复（silence/follow_up/阈值/首扫）、人格模式提示词、QQ空间随机说说 |
| v0.9.2-preview.47 | 白天休息恢复精力（rest window + 空闲休息） |
| **v0.9.2-preview.48** | **记忆系统升级：生命周期/TTL、BM25+MMR、修订号校验、证据链、管理面板** |
| **v0.9.2-preview.49** | **随机回复 QQ 空间一级评论（独立随机循环、去重、模型回复、可手动测试）** |

---

## 1. 定位与边界

CTM 是 **对话认知与表达层**，不是替代 AstrBot 的平台或模型层：

- **记忆**：短期记忆（话题摘要/断言/情节）+ 长期记忆（`lt_memories`）两路；按预算注入；
- **连续性**：话题软边界/回溯/硬切；关系状态、角色状态与人格状态 L/M/S；
- **人味**：意图感知、人格模式路由（daily/comfort/playful/serious）、表达变异（EVL）、短消息分段；
- **主动**：promise/tension/follow_up/silence 候选 → 闸门 → 原会话自发送；可选随机发 QQ 空间；
- **自包含**：本地 SQLite、单连接 + 单写 worker、零第三方依赖；外部适配器/插件均可降级；
- **可解释**：`turn_logs`、`/ctm why`、`last_recall`、`/memory/trace`、`/memory/recall-test`。

### 不做

- 不把 LivingMemory / FAISS / Embedding / 图谱作为依赖或默认后端；
- 不把 CTM 改成第三方记忆插件的消费者；
- 不改写 `system_prompt`（市场审查约束）；
- 不在消息热路径做同步 LLM 或同步大 DB 写；
- 不做跨会话/群发主动消息；Qzone 只通过已安装的 `astrbot_plugin_qzone` 公开接口发布。

---

## 2. 文件地图（当前）

```
astrbot_plugin_ctm/
├── main.py                      唯一装配点：hook、生命周期、主动/QQ空间循环、页面注册
├── config.py                    强类型配置 + load_config()（与 _conf_schema.json 对齐）
├── _conf_schema.json            面板 schema（14 组）
├── ctm/
│   ├── core/
│   │   ├── memory_caller.py     core → memory 的唯一接线（召回/写入/工具/就寝检索）
│   │   └── injection.py         InjectionBuilder：模板/预算/临时内容注入（旧 ctm/injection.py 为兼容门面）
│   ├── memory/                  recall/write/store/agentic 子模块（short/long/fusion/conflict）
│   ├── memory_store.py          短期记忆评分（relevance/salience/recency/usage + 缓存）
│   ├── longterm/
│   │   ├── store.py             lt_memories / lt_audit / lt_evidence；迁移前 backup；生命周期 SQL
│   │   ├── manager.py           抽取队列、候选合并、TTL、supersede、use_count、修订号校验、管理方法
│   │   ├── retriever.py         overlap + BM25/IDF + MMR + 近重复压制 + 探索位
│   │   ├── config.py            LongTermConfig（回召权重、TTL、MCP 预算等）
│   │   └── extractor.py / prompts.py
│   ├── persona/                 L/M/S 状态、抽取、演化、渲染、存储；sleep.py 就寝决策
│   ├── character.py             精力/心情滑块/健康/休息；角色片段渲染
│   ├── proactive.py             主动候选/闸门/落库/投递；qzone_publisher 可选钩子
│   ├── intent/                  意图规则+模型融合、人格路由、关系微调
│   ├── evl/                     分句、语气词、模糊、不完美、typing
│   ├── shared/                  types、session_groups（共享 alias）、session_migration
│   ├── integrations/qzone.py    可选检测 astrbot_plugin_qzone 并调用 qzone_api
│   ├── adapters/                记忆适配器（sqlite / living_memory / memory_companion 兼容）
│   ├── store.py                 CTM 主 SQLite 入口（唯一 SQL 出口之一；longterm 另有独立 store）
│   ├── commands.py              /ctm 管理命令
│   ├── web_api.py               /memory/detail、/memory/trace、/memory/recall-test 等页面 API
│   ├── sql/                     001–007 迁移（sessions/topics/memories/…/persona_changes）
│   ├── auth.py / selfcheck.py / strategies.py / registry.py / capabilities.py / ...
├── pages/login/                 同行小屋（登录/新手/长期记忆/角色/主动/策略/健康）
├── pages/status/                旧「同行空间」只读状态页（含角色状态面板）
├── docs/                        DESIGN / MEMORY_UPGRADE_PLAN / PERSONA / ROADMAP / ...
└── tests/                       441 条测试（标准库 unittest）
```

### 依赖规则（更新）

| 规则 | 说明 |
| --- | --- |
| 记忆/状态核心尽量不 import AstrBot | `ctm/longterm`、`memory`、`persona`、`character`、`proactive` 可脱框架测试 |
| 边界适配延迟/容错导入 | `web_api.py` 导入 `astrbot.api.web`；`integrations/qzone.py` 延迟导入 `star_map`；失败降级 |
| `memory` 包不 import `ctm.core` | 只接收 shared types；`core/memory_caller.py` 是唯一接线 |
| `main.py` 构造所有长生命周期对象 | Store / MemoryCaller / PersonaCaller / Archiver / LongTermMemory / ProactiveManager |
| 召回与写入隔离 | 召回只读；写入由归档 worker/长期 worker 串行执行 |

---

## 3. 每轮主链路

```
消息入口 (priority=1000, ctm_on_event)
  → 媒体窗口/聚合（aggregation/adaptive）
  → Perception.extract
  → 话题判定（规则 + 可选并行/合并模型，TopicJudge）
  → MemoryCaller.recall_short（MemoryStore，缓存）
  → 关系状态/角色状态 advance
  → Intent 规则+模型融合；PersonaRouter（daily/comfort/playful/serious，带驻留）
  → Character.apply_turn（情绪滑块/健康/休息触发）；Persona.observe_turn
  → Cognition.decide → TurnDecision
  → 话题动作落地（压栈/弹栈/硬切）
  → event.set_extra(DECISION_EXTRA)

on_llm_request
  → 取决策；缺/失败降级不阻断
  → MemoryCaller.recall_long（BM25+MMR、scope、预算、修订号）
  → InjectionBuilder.build + 预算装箱 + cap_by_ratio
  → _attach_temp_part(TextPart.mark_as_temp)（不改 system_prompt）
  → Persona/Character 片段注入；persona 开关/影子；turn_logs

LLM

on_llm_response
  → Archiver.enqueue（摘要/断言/情节；传入会话修订号）
  → MemoryCaller.write_longterm（roleplay/irony 拦截；共享 scope；revision 快照）
  → LongTermMemory worker：抽取 → 修订号校验 → 候选合并/生命周期/证据 → prune(归档)
  → 主动行为扫描与 QQ 空间随机说说独立循环
```

### 3.1 hook 与入口

| 阶段 | 入口 | 约束 |
| --- | --- | --- |
| 消息 | `ctm_on_event` → `on_message` | 吞异常、不阻断；命令放行；管理员 `/ctm` |
| 请求前 | `ctm_on_llm_request` → `on_llm_request` | 只追加；失败降级；不得改 system_prompt |
| 响应后 | `ctm_on_llm_response` | 只入队；不 await 归档 |
| 命令 | `ctm_command` | `/ctm` 仅管理员；`/ctm qzone status|post` 等 |
| 卸载 | `terminate` | 限时取消 proactive/qzone/worker、flush、checkpoint、关闭 DB |

---

## 4. 数据模型

### 4.1 CTM 主表（15 张）

`sessions / session_state / topics / topic_stack / memories / relationship_state / turn_logs /
archive_failures / plugin_meta / character_state / proactive_intents / local_accounts /
auth_sessions / character_history / persona_changes`

- `memories`：短期记忆 `summary / assertion / episode`；字段含 `keywords / emotional_salience /
  importance / confidence / recall_count / corrected_count / source_turn_id`；
- `session_state`：话题切换计数；`plugin_meta`：跨重载小状态（含 `session_revision:*`、`qzone:next_post_at`、就寝计划等）；
- `character_state`：`energy / mood / extra_json / updated_at / reasons_json`（健康、休息窗口、生病日期都在 extra）；
- `character_history`：每 persona 每分钟采样、保留 7 天；
- `plugin_meta` 不随 `purge_sessions` 删除，修订号因此能阻止旧任务写回。

### 4.2 长期记忆表（3 张 + 基础设施）

`lt_memories` 字段：

`id, scope_type, scope_id, platform_id, source_session, kind, slot_key, content, importance,
confidence, status, source, dedupe_hash UNIQUE, evidence_count, use_count, created_at,
updated_at, last_used_at, expires_at, superseded_by, superseded_at, archived_at,
dormant_until, ttl_kind`

- 状态：`active / candidate / dormant / archived / superseded / stale`
- kind：`profile / preference / event / task / fact`
- `lt_audit`：审计；`lt_evidence`：来源对话摘要（独立表，不参与检索/排序）；
- `LongTermStore.init` 负责建表；旧库缺列时**先 SQLite backup API 备份**再 ALTER；失败不删旧库。

### 4.3 作用域与共享

- 普通私聊：`user = platform:sender`；群聊可读 `group = platform:group` + 用户 scope；
- 共享映射：`memory.shared_sessions` / 设置页 `shared_session_ids + shared_session_alias`；
  - 短期记忆键：`shared:<alias>`；
  - 长期 scope：`user:shared:<alias>`（合成 platform=shared, sender=alias）；
  - 话题栈、角色、关系、主动 followup 仍按原 session 隔离；
  - 启动时 `session_migration` 幂等迁移旧短/长期记忆，旧行保留。

---

## 5. 记忆系统（v0.9.2-preview.49 升级后）

### 5.1 短期记忆

- `MemoryStore.recall_candidates`：按 `session_id`（共享映射后）取候选，按
  relevance/salience/recency/usage 加权；`summary/assertion/episode` 上限与预算独立；
- `RecallItem` 增加 `components` 字典（relevance/salience/recency/usage），服务可解释；
- 短期缓存：`_cache` 按 `(session, topic, emotion, limits)`；写入/删除/`mark_recalled` 失效；
- 归档写入 `memories` 使用共享 canonical session；不参与长期生命周期。

### 5.2 长期记忆生命周期

| 状态 | 进入方式 | 注入 | 恢复 |
| --- | --- | --- | --- |
| active | 新写入/转正/恢复 | 是 | — |
| candidate | 低置信/重复不足 | 否（候选） | 再次证据转正 |
| dormant | TTL 到期（`expire_due`） | 否 | `restore` 清 TTL |
| archived | 手动归档 / 整理/溢出 (`_prune_scope`) | 否 | `restore` |
| superseded | 同槽新值替代旧值 | 否 | 可恢复（旧值） |
| stale | 旧事实手动/自动标记 | 否 | 可通过 restore |

- **TTL 默认**：event 7d / task 14d / preference 180d / fact 365d / profile 永久（0）；
  版本/配置类 fact 额外 7 天；新行写入 `expires_at/ttl_kind`；旧行无 TTL 保持可召回；
- **同槽替代**：`_try_update_slot` 创建新 row，旧行 `superseded` + `superseded_by`，
  旧 dedupe_hash 改为历史哈希以保留唯一键；`_apply_candidate` 同 hash 不同内容也走替代；
- **强化**：自动注入不再 `touch`；显式 `search`/工具调用才 `use_count+1`、`last_used_at`；
- **整理**：`_prune_scope` 超限/超 retention 改为 archive；`_try_merge_similar` 合并证据，
  不靠相似度直接删除相反陈述；
- **过期回收**：`_build_recall_text` 先 `apply_lifecycle`；`list_scope` 仍只读 active。

### 5.3 召回（长期）

```
用户 query（+ 当前话题标题扩展）
  → scope active rows（最多 200）
  → apply_lifecycle
  → _collapse_slots（同槽最新）
  → Retriever.score：
       词面 = 0.45*旧 overlap + 0.55*BM25/IDF（可关）
       + importance*w + recency*w
       - repetition penalty（use_count）
  → MMR 头部重排（最多 48 条，预计算 bigram；lambda=0.1，可关）
  → min_score/profile cap/profile_off/max_items/near_dup/budget
  → 探索位（全部用过→换入未使用长尾）
  → 渲染块 + last_recall(query/strategy/scopes/hits/scores/dropped/rows)
```

- BM25：`_build_corpus_stats` 统计候选内 df/avgdl；`_bm25_lexical` 按 IDF 与
  长度归一化返回 0..1；无 corpus/关闭时回退旧 overlap；
- MMR 只重排头部，避免 O(n²) 超时；管理页 recall-test 真机 200 候选约 0.15s；
- Query expansion 只在 `MemoryCaller.recall_long` 追加当前话题标题（有限范围），不翻长期历史；
- 自动召回不 touch；`use_count` 为显式使用强化，探索位仍保留。

### 5.4 写入一致性与证据

- **会话修订号**：`Store.session_revision(sid)` / `bump_session_revision` /
  `bump_session_revisions_prefix`；`/new`（自动/手动）、`/ctm switch hard`、`/ctm purge` 递增；
- `WriteEvent.revision` 随任务携带；`LongTermMemory` 在调用模型前、写候选前两次 `_job_still_valid`；
  旧任务作废不写库；`purge_sessions` 不删 `plugin_meta` 修订号；
- **备份**：长期库迁移前 `backups/ctm-lt-<ts>-before-migration.db`；
- **证据链**：`lt_evidence`：`memory_id, session_id, turn_id, role, excerpt, content_hash, created_at`；
  创建/合并/替代/更新写入；`store.list_evidence` 只给管理页；不参与 BM25/MMR/Prompt；
- **幂等**：`dedupe_hash` 唯一、同 hash 只累计证据；归档/恢复重复调用幂等；
- **失败边界**：抽取失败/取消不写；证据/审计失败不阻塞；迁移失败不删除旧库。

---

## 6. 人格、角色与就寝

### 6.1 人格状态层（persona，默认开启）

- L（锚点白名单特质/速率限制）、M（情绪/关系趋向）、S（来源分流的动态状态）；
- 规则信号 + 异步 LLM 抽取（间隔/强反馈；roleplay/反讽/followup 不调度）；
- `PersonaCaller`：状态、日志、回滚、锚点；`/ctm persona`；`persona.enabled` 默认 true；
- `core/injection.py` 人格软约束；`persona_mode_prompts` 可在设置编辑
  daily/comfort/playful/serious 四种模式的约束；
- `persona.sleep`：每晚 `sleep_plan_hour`（默认 20:00）后按日期/人格/长期记忆/模型决定
  bedtime；范围 21:00–03:00；跨年夜、除夕规则回退 00:30；特殊日模型可 `exception=true`
  （须 reason 依据；`sleep_exception_enabled`）；按夜缓存；`/ctm sleep [status|decide]`。

### 6.2 角色状态（character，默认开启）

- `energy`：清醒衰减 2%/h、夜间睡眠恢复 18%/h、白天休息恢复 12%/h；
- **情绪单滑块**：`mood` 0..1 → 难过/低落/平静/轻松/开心/兴奋；每轮最多 ±0.08；不同时叠加；
- **健康（角色自己的）**：`health` + 五档健康状态；只由角色睡眠/精力透支/角色事件演进；
  用户症状不改角色健康；低精力时按 persona+日期确定性概率着凉生病；睡眠/休息恢复；
- **白天休息**：消息含午休/午睡/小憩/休息一下/躺一会等开 rest window（默认 45min）；
  `/ctm rest [minutes]`；空闲超过 `rest_idle_after_hours=2` 后超出部分按空闲休息；
  休息时段不扣清醒衰减；与夜间睡眠重叠不重复；`energy` 低时 `format_segment` 显示；
- 注入「角色此刻」：精力/心情标签/健康/时段；`/ctm character`、`/api/character`；
- 状态存 `character_state`，健康/休息窗口在 `extra_json`；不改 schema。

---

## 7. 主动行为与 QQ 空间

### 7.1 主动消息

- 候选来源：`promise`（未完成承诺，超过 14 天的旧承诺忽略）、`tension`（关系张力）、
  `follow_up`（长期 task，共享 scope 解析回真实平台会话）、`silence`（沉默后的轻问候，
  kind=`check_in`）；
- 闸门顺序：enabled → allowed_platforms → quiet_hours(+fuzz) → active窗口48h →
  min_silence（默认 4h）→ min_interval（24h）→ daily_cap → energy_floor(.3) →
  confidence_threshold(.35) → daily dedupe；`tension_threshold=.35`；
- 首扫：启动/重载约 15s 后先扫一次；scan_interval 默认 10min；
- `last_scan`：候选/created/sent/acked/skipped/qzone/purged；有候选未发送写 INFO；
- 只投递原会话；`_send_proactive` 用 `context.send_message`；失败重试一次后 skipped；
- 宿主插件可 `on_ctm_proactive_intent` 接管（`acked`）；`last_proactive_sent` 让首条回复识别为
  `proactive_followup`；
- 发送前可选 `render_scene` 人格润色；`proactive.polish_provider_id` 留空不润色；
- `/ctm intents` 查看；页面「主动关怀」。

### 7.2 QQ 空间随机说说（可选）

- 检测 `star_map` 中已激活且带 `qzone_api.publish` 的 `astrbot_plugin_qzone`（Zhalstar）；
- **不绑定主动聊天**：独立 `_qzone_loop`：
  - 首次延迟基准 `qzone_first_delay_minutes=20`（约 10–30 分钟随机）；
  - 之后在 `qzone_min_interval_hours=4`–`qzone_max_interval_hours=12` 均匀随机；
  - 静音时段（复用 proactive.quiet_hours/fuzz）顺延；`qzone:next_post_at` 持久化，
    reload 不重置；插件晚加载每 5 分钟探测；失败 5–30 分钟重试；
- 内容：`_compose_qzone_post` 用当前模型按角色心情/精力/健康 + 随机日常主题生成 25–80 字；
  不传私聊正文/具体用户/承诺/健康诊断；模型失败回退安全模板；
- 发布：`qzone_api.publish(text, images=[], client=qzone.cfg.get_client())`；
- `proactive.qzone_enabled` 默认 true；`/ctm qzone status|post <text>`（管理员）；
- 概览 `qzone_available/qzone_next_at`；`last_scan.qzone`（历史字段）。

### 7.3 随机回复空间评论（v0.9.2-preview.49）

- 独立 `_qzone_reply_loop`（任务 `_qzone_reply_task`），不与主动聊天/随机说说绑定：
  - 首次基准 `qzone_reply_first_delay_minutes=15`（约 7–22 分钟随机）；
  - 之后在 `qzone_reply_min_interval_hours=1`–`qzone_reply_max_interval_hours=4` 随机；
  - 静音时段顺延；`qzone:next_reply_at` 持久化；插件晚加载每 5 分钟探测；
- 读取：`ctm/integrations/qzone.py::list_qzone_own_posts` 调用 Qzone `service.query_feeds(
  target_id=str(uin), num=5, with_detail=True)`，只查机器人自己的空间说说；
- 候选：只取 `parent_tid is None` 的一级评论、排除自己（`uin == bot_uin`）、空内容、
  无 `tid`、已被机器人回复（`parent_tid == comment.tid` 且 `parent_uin` 匹配）以及
  `qzone:replied_comments` 中的 key（`post_ref:comment_tid`，保留最近 300）；
- 随机选一条后 `_compose_qzone_reply`：当前模型按「说说正文 + 评论者昵称 + 评论正文」
  生成 10–60 字，不传私聊/隐私；失败回退安全模板；
- 发布：`reply_qzone_comment` → Qzone `service.reply_to_comment(post, comment, content=...)`；
  成功后记录 replied key；
- 配置：`qzone_reply_enabled/qzone_reply_first_delay_minutes/qzone_reply_min_interval_hours/
  qzone_reply_max_interval_hours`；概览 `qzone_reply_enabled/qzone_next_reply_at`；
- 管理命令：`/ctm qzone status` 显示开关，`/ctm qzone reply` 手动尝试回复一条。

---

## 8. 意图、表达与注入

- **意图**：规则 + 可选 parallel/merged 模型；`IntentConfig`；`persona_router` 带 min_residence；
  `persona_mode_prompts` 可编辑四种模式；`/ctm intent` 无（由注入和日志体现）；
- **人格模式**：`daily / comfort / playful / serious` 是 CTM 自动选择，不是 AstrBot 人格；
- **EVL**：sentence 分句、filler、fuzzer、imperfection（受控关）、typing 分段；
- **注入**：唯一 `InjectionBuilder`（`ctm/core/injection.py`）；不修改 `system_prompt`，
  一律 `_attach_temp_part` 追加临时 TextPart；预算 `memory.injection_budget_tokens` +
  `injection.*`；`cap_by_ratio` 防止 prompt 暴涨；
- `InjectionBuilder.build` 读取 `persona_constraint` 时优先使用设置的
  `intent.persona_mode_prompts`，缺失回退内置默认。

---

## 9. 配置、管理命令与页面

### 9.1 配置

`basic`（总开关/时区/数据库/认证）→ `memory`（预算、共享会话）→ `longterm`
（抽取/召回/工具/隐私/lifecycle TTL）→ `topic` → `intent` → `character` → `proactive`
→ `expression` → `evl` → `relationship` → `injection` → `adapter` → `observability` → `persona`。

默认值双写：`config.py` 与 `_conf_schema.json` 必须一致；`load_config({})` 生成快照 fixture；
旧配置缺新键回退默认；`memory.shared_session_ids` 是列表（面板可添加），`shared_sessions` 保留 JSON 高级项。

### 9.2 命令（`/ctm`，管理员）

`status / topics / memory / longterm / forget / stale / character / rest [minutes] / intents /
expression / persona / sleep / switch hard / reset-auth / export / replay / why / purge /
health / doctor`，以及
`/ctm sessions`（最近 session ID）、`/ctm qzone status|post <text>`（QQ空间检测/测试）。

### 9.3 页面 API（仅插件页面 bridge 使用；页面已登录管理员）

- 长期记忆：`GET /memories`；`GET /memory/detail?id=`（状态/TTL/使用/证据）；
  `GET /memory/trace`（last_recall + 状态统计 + lifecycle TTL）；`GET /memory/recall-test?query=&scope=`
  （Retriever 探测，不注入不 touch）；
- 写操作：`POST /longterm/archive`、`/restore`、`/edit`、`/delete`、`/stale`；
  `POST /memory/delete`、`/memory/edit`；
- 角色/主动/策略/健康：`/character`、`/character/history`、`/relation`、`/intents`、
  `/intents/ack`、`/strategies`、`/health`、`/selfcheck` 等；
- 页面：「同行小屋」长期记忆 tab 增加生命周期统计、召回追踪、召回测试、详情/证据、归档/恢复；
  「同行空间」读取 `/character` 显示角色状态；静态资源带版本 query 避免旧 JS 缓存。

---

## 10. 工程不变量（当前）

| 编号 | 不变量 | 检查点 |
| --- | --- | --- |
| I1 | 不改 `system_prompt`；临时 TextPart 追加；唯一注入构建器 | code review + 测试/entry_fallback |
| I2 | 两个 LLM hook 只追加不阻断 | code review/测试 |
| I3 | 硬切不在 `on_llm_request` 执行 | callsite/命令 |
| I4 | `TurnDecision` 有 reason 并落 turn_logs | `/ctm replay` / `why` |
| I5 | 注入有预算 + 比例上限 | `cap_by_ratio` / pack |
| I6 | 归档队列不持有 event/消息链对象 | ArchiveJob 只带文本快照 |
| I7 | 任何失败不得阻断消息 | 异常吞掉/降级 |
| I8 | 召回按 session/共享 scope 隔离 | SQL/共享测试 |
| I9 | `config.py` 与 schema 默认值一致、snapshot fixture 同步 | `test_config_schema_parity` / `test_refactor_guardrails` |
| I10 | 卸载限时，超时可取消 | `terminate` / Task cancel |
| I11 | 只有显式 search/工具调用强化 `use_count`；自动注入不 touch | manager/recall 测试 |
| I12 | 长期写入必须受修订号校验；旧任务不得写新记忆 | `_job_still_valid` |
| I13 | 迁移前备份；过期/归档不物理删除；旧数据可召回 | `LongTermStore.init` / lifecycle 验证 |
| I14 | 证据原文只在 `lt_evidence`，不参与检索/Prompt | manager/store/API |
| I15 | 自动注入与主动行为同一轮不重复/不刷屏（去重/间隔/预算） | proactive gates/dedupe |

---

## 11. 失败降级与可观测

| 场景 | 行为 |
| --- | --- |
| 请求前无决策 | 不注入，正常回复 |
| 长期召回超时/异常（默认 800ms） | 放弃注入；`last_recall.degraded` 标记；不影响回复 |
| 无 provider/模型失败 | 规则回退；就寝/润色/主动/Qzone 均回退安全模板 |
| 数据库读失败 | 返回空状态，判定退化为延续 |
| 归档/队列满 | 丢弃该轮并计数；不反压消息链路 |
| 长期抽取失败/取消 | 不写；不删除旧库；迁移失败告警 |
| Qzone 插件缺失/失败 | 跳过，不影响聊天主动消息 |
| 共享记忆迁移失败 | 只告警，启动继续；旧行保留 |
| 人格抽取失败 | 规则信号兜底 |

日志码：`INFO_DECISION / INFO_MEMORY / INFO_CHARACTER / INFO_LONGTERM ...`、`WARN_* / ERROR_*`；
`last_recall`、`last_scan`、`health.selfcheck`、`/ctm health|doctor|why|replay`。

---

## 12. 性能与验证

| 项 | 目标/约束 |
| --- | --- |
| Perception/决策 | 规则 <20ms；LLM 可选层独立超时 |
| 长期召回 | 仅索引读；默认 timeout 800ms；recall-test 21s→0.15s（MMR 头部限制+bigram 预计算） |
| 自动注入 | 不 touch 数据库；`use_count` 只由显式调用更新 |
| 归档 | 单 worker，失败重试/落 archive_failures；队列满不反压 |
| 迁移 | 旧库缺列才 backup + ALTER；旧行不补 TTL；幂等 |
| 测试 | 当前 `441 tests OK`；临时验证脚本覆盖 TTL/dormant/restore/superseded/证据/修订号/BM25 |

**本地验证记录（2027-01-02）**

- 全量 441 测试通过；
- TTL 到期→dormant、恢复 active、archive/restore、同槽 superseded + 新值 active；
- 自动 `recall` 不改 `use_count`，显式 `search` +1；
- 修订号变化使旧抽取任务失效；BM25/MMR 可解释；
- 真机：`v0.9.2-preview.49`，19 张表（含 sqlite_sequence），长期记忆 467 条，
  `/memory/trace` 正常，`/memory/recall-test` 0.15s `hits=200 injected=20 strategy=bm25+mmr`。

---

## 13. 已知边界与后续

- 向量/重排/图谱仍为可选实验，不在默认依赖；本次只落地 BM25/IDF + MMR；
- 证据原文默认仅管理页可见；如需“深读/重新总结”可在后续接模型，不改检索索引；
- `memory.shared_sessions` 迁移为幂等复制，不物理删除旧 scope 行；
- `lt_evidence` 为新增表（schema v7 不变；表数 19 含 sqlite_sequence），旧库自动补列/建表；
- 主动消息/Qzone 的 `last_scan` 结构可能随版本扩展，页面按字段可选读取；
- 细节规范见 `MEMORY_MODULES.md`、`PERSONA.md`、`ROADMAP.md`、`TESTING.md`。
