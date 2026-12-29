# CHANGELOG

## v0.9.2-preview.42（本地预览版，未发布）

### 共享记忆：设置页配置 + 旧数据迁移

- 设置页（`_conf_schema.json` memory 组）新增可直接添加的 `shared_session_ids` 列表和
  `shared_session_alias`（默认 `me`）；无需手改 JSON 配置文件。高级项 `shared_sessions`
  仍支持多组 alias；`/ctm sessions` 列最近会话 ID。
- 启动时幂等迁移旧数据：`ctm/shared/session_migration.py`
  - 短期记忆：旧成员 session 的 `memories` 复制到 `shared:<alias>`（按 type+content+turn 去重）
  - 长期记忆：旧 `user:<platform>:<sender>`（群会话为 `group:`）复制到 `user:shared:<alias>`
    （按目标 scope 的 dedupe_hash 去重）
  - 旧行保留，不删除；重复启动不会重复写入；配置列表与 JSON 高级项可合并。
- `main.initialize` 在长期记忆初始化后执行迁移，失败仅告警不拖垮启动。
- 原短期 `memories` 读取/归档写入、长期记忆所有入口均使用共享映射（preview.41 已接）。
- 全量 441 tests OK；本地临时验证迁移与幂等通过。

---

## v0.9.2-preview.41（本地预览版，未发布）

### 多会话共享一份记忆

- 新增 `ctm/shared/session_groups.py` 与 `memory.shared_sessions`（JSON 字符串，默认 `{}`）：
  alias -> session_id 列表，支持把微信、QQ 等不同平台会话归为同一记忆身份。
- 短期记忆：归档摘要/断言/情节与MemoryStore召回使用 `shared:<alias>` 作为 memory session_id；
  同一 alias 的会话共享短期记忆包。
- 长期记忆：映射会话使用合成 scope `user:shared:<alias>`（platform=`shared`, sender=`alias`）；
  召回、抽取写入、memory_search/save/forget、`/ctm longterm list/delete`、`/ctm forget`、
  就寝决策的长期记忆检索都走同一映射。
- 未配置的会话保持原行为；话题栈/角色状态/关系/主动 followup 标记仍按原会话隔离。
- 新增 schema 项与配置快照；全量 441 tests OK（未新增合成测试文件）。

---

## v0.9.2-preview.40（预览版，未发布市场）

### 插件界面补角色状态（M1）

- `pages/status/` 旧「同行空间」新增「角色状态」面板：精力、心情滑块（含情绪标签）、
  健康（含健康状态）、时段、最近演进；通过 `/character` API 读取。
- `pages/login/` 同行小屋角色卡新增健康条（health）、情绪标签与健康状态标签。
- 两个页面静态资源加 `?v=40` 缓存后缀，避免旧 `app.js` 缓存导致看不到新字段。
- 全量 441 tests OK（无 schema/后端接口变更）。

---

## v0.9.2-preview.39（本地预览版，未发布）

### 修正健康归属：角色健康只跟角色自己走

- 移除用户消息症状关键词（发烧/头疼/失眠等）修改 `CharacterState.health` 的逻辑；用户健康不再混入角色健康。
- 角色健康由角色自己的睡眠/精力/角色事件演进：
  - 充足睡眠恢复健康；连续睡眠不足/清醒透支降低健康；
  - 精力 < 0.30 时“精力透支”，按 `persona_key:日期` 做确定性概率判定，可能“着凉生病”（health -0.15，同一日期只判一次，`extra._sick_day` 防重复）；
  - 健康状态仍由 health 阈值派生：健康/略疲惫/不适/生病/虚弱。
- `/ctm character`、`/api/character`、「角色此刻」显示的是角色健康；用户症状仍会由角色共情回应，但不写入角色健康。
- `persona.enabled` 默认改为 `true`（仍可在面板关闭；关闭后不做人格注入/演化/就寝决策）。- 不改 schema；全量 441 tests OK。

---

## v0.9.2-preview.38（本地预览版，未发布）

### 心情与健康状况

- 情绪改为单一滑块（滑动变阻器）：`mood` 0..1 映射为
  难过→低落→平静→轻松→开心→兴奋，每轮最多移动 ±0.08；同一轮只朝一个方向变化，
  不同时叠加多种情绪。`mood_state` 由滑块落点派生。
- 新增独立健康值 `health`（0..1）与状态：健康/略疲惫/不适/生病/虚弱；
  发烧/高烧/住院/受伤等重症词、头疼/咳嗽/失眠等轻症词、好多了/退烧等恢复词
  会影响健康；健康不等同于心情差；睡眠逐步恢复健康。
- `CharacterState.to_dict` / `/ctm character` / `/api/character` 增加 mood_state、health、health_state；
  注入的「角色此刻」显示当前情绪标签与健康状态（仍受 max_inject_chars 限制）。
- 健康值存 `extra._health`，不改数据库 schema；老状态默认健康 1.0。
- 参考虚拟宠物分层（情绪层级/需求/事件情绪）思路：心情、健康、精力分开维护，只把当前落点注入。

---

## v0.9.2-preview.37（本地预览版，未发布）

### 就寝时间支持长期记忆与特殊日例外

- `PersonaCaller.get_sleep_plan` 决策前通过 `MemoryCaller.search_longterm_session` 读取最多 8 条相关长期记忆
  （睡眠/作息/熬夜/跨年/除夕/春节/旅行/生日/考试/约定/今晚/明天），连同人格 L 层倾向、关系、日期一起交给模型。
- 模型输出新增 `exception`：长期记忆/节日依据充分时可在正常 21:00–03:00 范围外选择合法 HH:MM，
  但必须给出 reason；`persona.sleep_exception_enabled`（默认 true）可关闭例外。
- 规则回退仍只有跨年夜/除夕 00:30、其余基础作息；无依据时模型不能随意设 exception。
- 新增 `persona.sleep_exception_enabled` 配置与 schema；全量 441 tests OK（未新增合成测试文件）。

---

## v0.9.2-preview.36（本地预览版，未发布）

### 就寝规则补齐除夕

- `sleep.rule_bedtime` 增加农历除夕：按完整夜晚日期 `YYYY-MM-DD` 查表（2024–2040 春节日期，除夕 = 前一天），
  不再只用 `MM-DD` 匹配；避免不同年份同月日（如 2 月 7 日）误判。
- 除夕夜及次日 00:00–05:59 仍归除夕夜，回退 `00:30`（除夕守岁）；跨年夜同样 `00:30`；
  其他日期回退基础作息；模型提示明确包含“除夕/春节”。
- 新增 2024–2040 除夕表；表外年份由模型判断/基础作息兜底。

---

## v0.9.2-preview.35（本地预览版，未发布）

### 夜间就寝时间由人格/日期/模型决定

- 新增 `ctm/persona/sleep.py`：每晚 20:00 后决定 `bedtime`（默认范围 21:00–03:00），
  跨年夜规则回退 00:30；模型输出 JSON 校验（`bedtime/reason/confidence`），
  超时/失败/无 provider 回退规则或基础作息；按夜缓存（`sleep_plan:{persona_key}`），
  00:00–05:59 仍归属前一个夜晚。
- `PersonaCaller.get_sleep_plan()` 使用当前会话模型 + 人格状态 + 原生人格可用性（短哈希），不读全文。
- `main._character_cfg_for()` 把当夜 bedtime 作为 effective `character.sleep_start` 传给
  `advance/apply_turn/format_segment`（不写回配置）；`character` 深夜扣精力/睡眠恢复随时段变化。
- 新增 `/ctm sleep [status|decide]`（decide 强制重算）；配置新增
  `persona.sleep_decision_enabled/sleep_model_enabled/sleep_plan_hour/sleep_bedtime_min/sleep_bedtime_max`。
- 全量 441 tests OK；未新增合成测试文件。

---

## v0.9.2-preview.34（本地预览版，未发布）

### 人格状态层补齐三项

- **异步 LLM 人格抽取**：`persona/extract.py` 新增模型提示与 JSON 白名单解析；
  `PersonaCaller` 在规则信号命中或每 `async_interval_turns` 轮时后台调度（不阻塞回复），
  结果经 `observe_signals` 合并；超时/异常/无 provider 回退规则层，roleplay/反讽/followup 不调度。
- **M/S 来源分流与独立衰减**：`evolve.advance_context`；user_turn 同步关系并让 S 向 character 衰减；
  proactive_followup 保持 M 不变、S 用 0.3 权重 / 2 轮半衰期；system 不改状态。
  `PersonaState.S` 改为数值 energy/mood，`main._observe_persona` 传入关系与角色快照。
- **injection 搬迁**：实现移到 `ctm/core/injection.py`，`ctm/injection.py` 保留只读兼容门面；
  main/cognition/commands 改从 core 导入。
- 全量 441 tests OK（未新增合成测试文件）。

---

## v0.9.2-preview.33（预览版，未发布市场）

### proactive 场景渲染：无润色模型也生效

- `persona/render.py` 新增 `scene_style()`：把 L 层倾向压成 `warmth=warm / conciseness=concise` 语气标签。
- `ProactiveManager._compose` 支持场景渲染返回 `{prompt, style}`；无润色模型时用 `compose_message(intent, tone=style)`
  选择温和/简洁变体，不再总是固定模板；无 tone 时输出与旧版逐字一致。
- `PersonaCaller.render_scene` 在诊断中带 `style`；`main._proactive_scene` 透传。
- `persona.enabled=false` 时不传 style，模板保持旧行为。

---

## v0.9.0-preview.32（本地预览版，未发布）

### 人格状态增强系统（第一版落地）

- 新增 `ctm/persona/`（state/extract/evolve/render/store/log）与 `ctm/core/persona_caller.py`；
  L/M/S 状态存 `plugin_meta`，新增迁移 `007_persona.sql` 建 `persona_changes`（schema v7）。
- L 层白名单特质 + 锚点；规则信号抽取（语气/简洁/直接/幽默/正式/主动/耐心），
  roleplay/反讽/诱导/引用被过滤；L 准入四条件（独立来源/跨会话/正反比/时间跨度）+ 速率/锚点约束。
- `persona.enabled=true` 时对话轮在 character 之后注入 L/M/S 状态增量（临时内容块，不改 system_prompt），
  回写 `TurnDecision.persona_consumed_tokens`；`/ctm why` 显示人格段与 `native_persona_available`。
- proactive：发送前可经 `render_scene` 生成场景片段并交给润色；新增 `last_proactive_sent:{session}` 标记，
  `on_message` 首条回复识别为 `proactive_followup`；归档 `relation_nudge` 跳过 followup。
- 新增 `/ctm persona status|diff|log|revert|anchor show|reset confirm`；默认 `persona.enabled=false`。
- 全量 441 tests OK（本次没有往仓库留下合成测试代码；本地验收脚本不进仓库）。

---

## v0.9.0-preview.31（预览版，未发布市场）

### 记忆模块化（按现有两路记忆落地）

- 新增 `ctm/shared/types.py`、`ctm/memory/`（recall / write / agentic / logs / store 门面）、
  `ctm/core/memory_caller.py`；memory 对外只导出 `recall / write / revoke`，不 import core。
- 短期/长期召回经 `MemoryCaller`；长期写入改为 `memory.write`（反讽/角色扮演跳过抽取）；
  新增 `/ctm forget <id前缀>`；`memory_search / memory_save / memory_forget` 工具改走 caller。
- 四笔功能债：召回 `degraded` 可见（memory_diag/`/ctm why`）、冲突 `conflict_flags` 可见、
  写入 `revoke`、`TurnDecision.memory_consumed_tokens` 预算回写（agentic 每轮累计）。
- 新增可选 `longterm.recall.allow_agentic`（默认关）+ 预算/轮次/游标；`allow_agentic=False` 行为不变。
- 说明见 `docs/MEMORY_MODULES.md`；本地验收用的合成测试已清理，不把临时假件留在仓库。

---

## v0.9.0-preview.29（预览版，未发布市场）

### 长期记忆：事件记忆不再沉底

- 抽取提示强调「有意义的一次性经历」也要记为 `event`（考试/旅行/礼物/冲突/约定/成就等），
  不再因为只发生一次就被当成闲聊跳过；用户 prompt 带上当前日期，便于把“昨天/下周”写成具体日期。
- 新增 `longterm.extract.event_promote_threshold`（默认 0.55）：`event` 候选使用比通用
  `promote_threshold`（0.72）更低的转正阈值，一次经历也能直接进入 `active`，不再等第二次出现。
- 启动时把历史 `candidate` 事件（置信度 ≥ 阈值）自动转正，**保留原 updated_at**（事件时间不被改成今天）。
- 年度总结/回忆类查询（年度总结、今年、回顾、回忆、印象深、去年等）启用 review recall：
  给 `event` 记忆保底分 0.50，避免被画像/偏好挤出；`memory_search` 工具同样生效。
- 配置快照同步新增键。

---

## v0.9.0-preview.28（阶段3重构预览版，未发布市场）

### R4 · 事件流水线继续拆分

- `on_message` 抽出 `_finalize_turn`（话题/情绪/角色/表达落状态 + DECISION_EXTRA）与 `_record_turn_metrics`（计数器与召回/决策日志）；`on_message` 约 305 → 207 行。

### R5 · 启动与存储阻塞继续治理

- 插件启动的 `Store.init`、脏标题回填、popped 迁移、指令残句清理、话题栈裁剪、`LongTermStore.init` 改用 `asyncio.to_thread`；SQLite schema/事务/WAL/锁不变。

### R8-B · ActivePluginSlot

- 新增 `ctm/runtime.py` 的 `ActivePluginSlot`；`_ACTIVE_PLUGIN_SLOT` 成为主存储，`main._ACTIVE_PLUGIN` 继续作为外部兼容镜像同步更新，`active_plugin()` 返回值与 R8-A 语义不变。

### R10 · 登录页前端小步

- 纯 SVG 图表（line/radar/bar/legend）从 `pages/login/app.js` 拆到 `pages/login/charts.js`，通过 `window.CtmCharts` 注入；`index.html` 保持先 charts.js 后 app.js。
- `app.js` 1740 → 1557 行；Node 语法检查通过。

### 其他

- 统一 `character.py` / `proactive.py` 重复的 `HH:MM` 解析到 `ctm/timeutil.py`。
- 测试：纯标准库 `441 tests OK (skipped=37)`；AstrBot 本地运行时全量通过。

---

## v0.9.0-preview.27（阶段2重构预览版，未发布市场）

### R3 · 插件门面解耦

- 命令层：`topic off/on`、`expression off/on`、角色状态读取、主动行为状态、健康检查改用 `CtmPlugin` 只读门面；新增 `_set_topic_disabled` 语义对应的 `set_topic_disabled` 等公开方法。
- 页面 API：主动行为检查改用 `proactive_available`，归档队列长度改用 `archive_queue_size`。
- 自检：改用 `plugin_set_state` / `handler_binding` / `proactive_available` / `is_topic_disabled` / `started_at`，保留缺省兜底。

### R6 · 长期记忆拆分

- 召回 `select` 抽出同槽位冲突处理 `_collapse_slots`。
- 记忆写入 `_apply_candidate` 抽出 `_try_update_slot`、`_try_merge_similar`，保留槽位覆盖/同义合并/审计语义。

### R4 · 事件流水线

- `on_message` 抽出 `_prepare_turn_judgement`、`_resolve_turn_intent`；保持话题判定、并行意图任务、override 消费与合并模式兜底的原有顺序。

### R5 · 认证阻塞治理（小步）

- 登录/注册/状态/退出改由 `asyncio.to_thread` 调用；`AuthService` 公开方法加可重入锁串行化，PBKDF2 哈希不再阻塞事件循环。
- 存储访问进一步线程化、SQLite schema/事务/锁模型不变。

### 未在本轮（另案评审）

- R8-B `ActivePluginSlot`（外部兼容性未确认）。
- R10 前端页面拆分。
- 其余同步 SQLite 访问的全面线程化。

---

## v0.9.0-preview.26（重构预览版，未发布市场）

在 `v0.9.0-preview.25` 文档基础上，加入阶段 0+1 与 R8-A 行为保持重构；`preview` 分支保持非重构的 `v0.9.0-preview.25`。

### 阶段 0+1 重构

- R0：配置默认值、schema 叶子键、话题启发式 golden 快照；v5→v6 迁移夹具；延迟基线脚本。
- R1：`load_config` 拆分六组解析助手（387 → 91 行），默认值/夹取/键名不变。
- R2：统一模型调用（超时/异常）与 JSON 提取，保留 prompt、重试、失败降级语义。
- R7：拆分话题启发式结果构造与标记检测，12 例 golden 快照。
- R9：统一整数范围解析与 id 归一化，保留 strict/宽松旧语义。
- R8-A：`_set_active_plugin` / `_clear_active_plugin` 成为 `_ACTIVE_PLUGIN` 唯一写入口；保留 `active_plugin()`、页面 provider、`reload` 与“最后构造者生效”语义。
- 测试：纯标准库 `439 tests OK (skipped=37)`；AstrBot 本地运行时 439 tests OK；真机 AstrBot 4.30.3 全量通过（重构前基线验证）。

---

## v0.9.0-preview.25（预览版，未发布市场）

### 重写插件介绍

- 新增 `docs/INTRO.md`：一句话 / 简短版 / 完整介绍，可用于 README、市场卡片与团队说明。
- 重写 `README.md` 开头：定位为「AstrBot 的对话认知与表达层」，讲清记得住、接得上、
  有状态、会主动、听得懂、像个人，以及「一个决策点、一次注入、可观测、可关闭、自托管」的差异点。
- 更新 `metadata.yaml` 的 `short_desc` 与 `desc`（插件卡片与加载日志同步新介绍）。
- 无运行时代码变更。

---

## v0.9.0-preview.24（预览版，未发布市场）

### P3 · 人格路由 + 关系联动

- 新增 `ctm/intent/persona_router.py`：按文档规则把意图映射到 comfort/playful/serious/daily；
  最小驻留 2 轮防抖，支持 `persona_shadow` 影子模式（只记录建议不切换）。
- `on_message`/兜底决策接入路由：替换 `TurnDecision.persona_mode` 后再进入注入与归档。
- 关系更新（归档阶段）读取本轮 intent 做小幅微调：
  `mild_pressure / giving_face / testing / bonding / distancing / boundary_setting`，
  幅度小于情绪/话题驱动；受 `relation_nudge` 开关控制。
- 设置页「意图推理」新增 persona_router / persona_shadow / min_residence_turns / relation_nudge。

### P4 · 合并调用 A/B + Typing

- `intent.model_mode` 新增 `merged`：意图 JSON 并入话题判定同一次便宜模型调用，
  返回 `Verdict.intent_data`；若话题判定走启发式未调模型，则回退单独调用意图模型。
- 合并/并行可通过配置切换做 A/B（下降 >3pp 建议切回 parallel）。
- Typing 分段发送（preview.21/22）继续生效；`typing_max_chars` 控制单条长度。
- 测试新增 persona_router / 关系微调 / merged 返回 intent / 模型解析与融合用例。

---

## v0.9.0-preview.23（预览版，未发布市场）

### P2 · 意图模型层 + 融合 + 变异器

- 新增 `ctm/intent/llm_judge.py`：便宜模型并行调用，JSON 解析（含代码块包裹）、
  枚举闭集过滤、解析失败重试一次、超时/异常回退 None；`IntentJudge` 与话题判定并行。
- 新增 `ctm/intent/fusion.py`：规则 + 模型四象限融合，行为并集、模型情感、置信度取大。
- 意图规则高置信（≥0.85）直接返回不调模型；融合置信度低于 `intent.confidence_threshold`
  时不注入，避免普通闲聊被「意图不明确」打扰。
- 配置组 ⑤ 增加 `model_mode`（parallel/off）、`provider_id`、`timeout_seconds`。
- EVL 新增 `Fuzzer`（时间/数量模糊，默认概率 0.35）与 `ImperfectionInjector`
  （「（敲字）」，默认关；仅亲密>0.7 且非 comfort/serious）。
- 配置组 ⑨ 增加 `fuzzer_enabled/probability`、`imperfection_enabled/probability/min_intimacy`。
- 单测新增 `tests/test_intent_llm.py` 与 Fuzzer/Imperfection 用例。
- 未做：100 条人工标注集评估（等真实对话样本）。

---

## v0.9.0-preview.22（预览版，未发布市场）

### 聊天化标点

- 分句器改为聊天风格：去掉 `。`/`，`/`；`/`、` 与 `？`/`！`，改为换行或空格；
  长句在逗号处拆行（仍受 `max_fragments` 限制），不再把逗号变成句号。
- 分段发送同样去掉段尾标点；中文短句直接合并，不再额外加空格。
- 语气词改为直接贴在句尾（不再需要句号），问句不注入。
- 新增 `typing_max_chars`（默认 40）：单条消息过长时优先在空格/长度上限处切开。
- 代码块、行内代码、URL、Markdown 结构行保持原样。

---

## v0.9.0-preview.21（预览版，未发布市场）

### 分段发送（不再一次发一大段）

- 新增 `ctm/evl/typing.py`：按句号/问号/叹号切成最多 3 段，短句合并到约 16 字；
- 新增 `on_decorating_result` 钩子：纯文本 LLM 结果逐条发送，段间默认停 600ms；
  平台未实现 `event.send` 或结果含图片/引用时自动回退默认发送；发送失败不重复整段。
- 配置组 ⑨ 新增 `typing_enabled`（预览默认开）、`typing_max_segments`、`typing_min_chars`、
  `typing_delay_ms`；`/ctm expression off` 同时关闭分段发送。
- 与 EVL 分句/语气词配合：长回复从「一大段」变成「2–3 条短消息」。

---

## v0.9.0-preview.20（预览版，未发布市场）

### 少说一点、像人一点

- 意图注入裁剪：去掉「情感指向」等元信息行，回应建议缩短为短句，
  末尾加一行语气约束「口语、简短；不列点、不总结，除非用户要求」，降低主 LLM 变啰嗦的概率。
- 规则提示改写为简短指令（如「用户请你帮忙：直接给做法，一两句说清」）。
- EVL 新增 `Filler`：按模式低概率（默认 0.15）在句尾加「呀/啦/呢」，
  `comfort/serious` 严格禁用；代码/URL/问句/Markdown 行不动。
- 配置组 ⑨ 增加 `filler_enabled` / `filler_rate`；`/ctm expression off` 同时关闭分句与语气词。

---

## v0.9.0-preview.19（预览版，未发布市场）

### 意图规则层 + 软约束注入（P0/P1）

- 新增 `ctm/intent/`：`schema.py`（IntentResult / EmotionState / 枚举）、
  `rules.py`（请求行动/拒绝/不满/致谢/道歉/保守反讽）、`inject.py`（3–5 行 ≤150 字）。
- 反例优先：`能不能别说了` 判为 `complain` 而非 `request_action`。
- `TurnDecision` 新增 `intent` 字段（关闭时不出现）；注入追加在话题/关系/记忆/角色之后、
  裁剪之后，保证 ≤150 字的意图段不被尾部比例裁剪吃掉。
- 新增配置组 ⑤「意图推理」：enabled / rules_enabled / inject / confidence_threshold，
  预览版默认开启；未命中规则时不注入、不硬猜。
- 测试新增 `tests/test_intent.py` 与插件注入集成用例；推理仍为纯规则（模型层 P2）。

---

## v0.9.0-preview.18（预览版，未发布市场）

### 输入净化（P1-1 / P1-2）

- 新增 `perception.non_conversational_reason()`：识别 `<system_reminder>` 注入块、
  代码围栏、URL-only、shell 命令、内部枚举与过短短句。
- 入口与兜底判定跳过注入块/代码/URL/命令/枚举；短句仍参与对话，但不会成为话题标题。
- `title_for` 对非对话内容回退为「未命名对话」；启动时把历史脏标题改名（幂等，不归档不删数据）。
- 新增 `topic.min_conversational_chars`（默认 2）。
- 话题表新增「摘要」列；`summary=''` 显示「（轻话题·无摘要）」。

### EVL 分句（P0/P1 先行）

- 新增 `ctm/evl/`：`ExpressionPipeline` + `Fragmenter`（只做标点级分句）。
- 规则：超过 `min_sentence_length`（默认 24）的句子在顶层逗号/分号/破折号处拆成短句，
  最多 `max_fragments`（默认 3）段；代码块/行内代码/URL/引用内容不拆；不新增实词。
- 接入 `on_llm_response`，在归档/长期抽取之前改写；失败时保留原文。
- 新增配置组 `evl`（预览默认开启），`/ctm expression off|on|status` 可会话级开关。

---

## v0.9.0-preview.17（预览版，未发布市场）

### M5 · 拓展注册机制

- 新增 `ctm/registry.py`：`register_candidate_source` / `register_expression_modifier` /
  `unregister_all` / `freeze` / `registered_counts`。
- 候选来源接到主动扫描：与内置候选走同一套闸门；单来源异常只记 WARN，最多 50 条。
- 表达微调接到 `TurnDecision.expression` 生成后：只接受 segment/soften/emoji_intent/reason。
- 未注册时行为与 M2/M3 默认一致；接口契约见 `docs/EXTENDING.md`。

### M6 · 平台兼容性声明

- 新增 `ctm/capabilities.py`：从消息链探测文本/图片/文件/引用/媒体条数，不做平台分支；
  只有 `media_count > 0` 才使用媒体聚合窗口，无媒体不空转。
- 新增 `GET /capabilities`：最近一条消息的能力快照 + 平台矩阵；`/health` 增加注册表计数。
- README 增加平台兼容性与拓展章节；新增 `docs/PLATFORMS.md` 巡检步骤。
- 单测新增 `tests/test_registry.py`、`tests/test_capabilities.py`。

---

## v0.9.0-preview.16（预览版，未发布市场）

### 清理插件描述带来的日志噪音

- `metadata.yaml` 的 `desc` 从 3,800 字的历史变更记录压缩为 10 行功能简介；
  插件加载时不再把整段旧版本日志刷进面板日志。
- 版本号与功能列表以 `version` / `CHANGELOG.md` 为准，描述里不再写「当前为 vX」。
- 说明：日志里的 `Config key order fixed: injection/observability` 是 AstrBot 对
  设置页分组重排做的一次性顺序归一化（INFO），会自动保存，不是错误。

---

## v0.9.0-preview.15（预览版，未发布市场）

### 重做设置界面（AstrBot 插件配置页）

- `_conf_schema.json` 重排为 ①~⑪ 的编号分组：基础、记忆预算、长期记忆、话题与判定、
  角色状态、主动关怀、表达编排、关系、注入、存储、可观测性。
- 每组加一句话说明；每个字段补 `hint`，关键开关加 `obvious_hint`。
- 58 个高级项标记 `collapsed`，收进「更多配置」，常用项一屏可见。
- 依赖项加 `condition`：判定参数只在「启用话题判定」时显示，聚合参数只在开启聚合时显示。
- 补上 `character.sleep_fuzz_minutes` / `proactive.quiet_fuzz_minutes` 的 schema（此前配置里有、界面不显示）。
- **键名与默认值完全不变**，旧配置直接兼容；仅改呈现。

---

## v0.9.0-preview.14（预览版，未发布市场）

### 作息不固定：大致时段 + 浮动缓冲

- 新增 `character.sleep_fuzz_minutes`（默认 60）：核心睡眠窗口前后各缓冲 60 分钟，
  缓冲区内按 50% 计睡眠恢复；晚睡半小时不会完全不恢复，也不会把清醒当成深睡。
- 新增 `proactive.quiet_fuzz_minutes`（默认 30）：静音时段前后各放宽 30 分钟，
  避免起床时间浮动时过早收到主动消息。
- `/ctm status` 与自检显示「大致睡眠 23:30-07:00（±60 分钟）」。
- 后台「小屋状态怎么变」补作息浮动说明；关怀页补静音缓冲说明。
- 单测新增缓冲边界用例（`fuzzy_sleep_hours` / `in_quiet_hours`）。

---

## v0.9.0-preview.13（预览版，未发布市场）

### P1 / P2 收尾（零依赖图表 + 交互细节）

- **纯 SVG 图表（P2，无第三方库）**：
  - 角色状态页：24h 精力/心情折线图（含面积与图例）、当前状态雷达（精力/心情/亲密度/张力）。
  - 策略页：判定来源、相似度分桶横向条形图；关系张力时间改紧凑格式。
  - 新增 `character_history` 表（schema v6）：每 persona 每分钟采样一次、保留 7 天；
    接口 `GET /character/history?hours=24&persona_key=`。
- **列显示设置（P2）**：表格「列」菜单可勾选显示/隐藏列，按表持久化到 localStorage；
  仍默认自动隐藏整列为 0 的列。
- **自检降噪（P1）**：概览/健康的自检块可「收起/展开」，并提供「复制」按钮（含等级/标题/详情）。
- **关怀记录（P1）**：新增待处理/已投递/已接管/跳过统计与状态筛选标签，补触发条件说明。
- **排版**：表格正文 13px、正文色提亮；图表/雷达/条形图统一暗色细线风格。
- 看板娘属于 AstrBot 全局浮层，不在插件页面内，未做位置/气泡改动。

---

## v0.9.0-preview.12（预览版，未发布市场）

### 后台 UI/UX 评审落地（P0 + 部分 P1）

- **搜索与分页（P0）**：长期记忆/话题/决策/策略表格顶部新增搜索框与状态筛选；
  底部改为标准分页器（上一页 / 第 x / y 页 / 下一页），每页 10 条。
- **长文本（P0）**：内容/标题两行截断 + 悬停完整提示，点击打开详情弹窗（Esc/遮罩关闭）。
- **防误触（P0）**：一次性判定纠正与「标记接管」改为两步确认（5 秒内再点一次）。
- **可读性（P1）**：表格字号/对比度提升；相对时间（今天 / 昨天 / 日期）；
  徽章改为圆点+底色；整列为 0 的列（如决策「丢弃」）自动隐藏。
- **页面充实（P1）**：角色状态页补「小屋状态怎么变」说明；首页数字放大、时间戳弱化。
- 未做：ECharts 图表、自定义列显隐、看板娘交互（前者与零依赖约束冲突，后两者待定）。

---

## v0.9.0-preview.11（预览版，未发布市场）

### 后台表格可读性

- 所有表格默认只显示最近 10 条，底部「已显示 10 / N 条」+「显示更多」按钮，避免一屏 50 行。
- 会话/作用域列改为中文平台标签 + 4 位短后缀：网页聊天 / QQ / 微信 / 大肥鱼 / Telegram 等；
  悬停可看完整 session（`title`）。
- 时间改为紧凑格式（当天 HH:mm，跨天 MM-DD HH:mm），状态/动作/结论改为彩色徽章。
- 窄屏表格保留横向滚动，不再把列挤成一团。

---

## v0.9.0-preview.10（预览版，未发布市场）

### 首页插件介绍 + 后台更丰富、更温馨

- 首页（登录页左侧）在标题下方新增「它能做什么」：长期记忆、话题软边界、角色状态、
  主动关怀、表达编排、本地自托管 6 项说明，并补一句边界（每轮只注入一次、不跨会话群发）。
- 后台新增「角色状态」页签：按 persona 展示精力/心情进度条、时段与最近演进原因、关系近况。
- 后台新增「主动关怀」页签：列出 pending/sent/acked 意图、置信度与来源，pending 可「标记接管」。
- 概览页加温馨问候卡（按时段问候、当前精力/心情/时段、待回应关怀数）。
- 样式补暖色（琥珀/玫瑰）渐变与圆角卡片，保持与登录页一致的 Linear 暗色体系。
- 全流程（注册→摘要→进入→角色→关怀接管→返回→退出）已在无头浏览器与真机接口验证。

---

## v0.9.0-preview.9（预览版，未发布市场）

### 登录后的「同行小屋」后台（页内实现）

- 登录/注册成功后停留在摘要页（不自动跳转），显示 4 项指标与最近长期记忆。
- 点「进入」在页内打开后台（与登录页同一套 Linear 暗色风格）：
  - 概览：指标 + 自检结果 + 运行配置
  - 长期记忆：时间/作用域/类型/状态/内容
  - 话题 / 决策：最近记录
  - 策略：来源与相似度分桶、关系张力、最近原因链、一次性判定纠正
  - 健康：数据库、队列、自检、路径与大小
- 后台数据全部走 `AstrBotPluginPage` bridge；不依赖 iframe 顶层导航（面板 sandbox 无
  `allow-same-origin` / 顶层导航权限）。
- 后台提供「返回摘要」「退出登录」「刷新」；窄屏自动切为顶部横向页签。
- 修复登录/已登录视图在窄屏需要先滚过品牌区的问题。

---

## v0.9.0-preview.8（预览版，未发布市场）

### 修复：面板内登录页无法读取账户状态

- 根因：登录页在 AstrBot 面板 iframe 里直接 `fetch` 插件扩展 API，绕过了面板鉴权；
  而官方 bridge 又不透传 `Set-Cookie`。
- 修复：登录页优先走 `window.AstrBotPluginPage.apiGet/apiPost`；注册/登录响应额外返回
  `session_token`，前端存 localStorage 并在 `?token=` / `body.token` 里随请求带上；
  服务端同时兼容 Cookie（独立打开时仍可用）。
- 错误提示、重复注册识别、登出清理同步适配 bridge 的错误结构。
- 未改数据库结构；账户/会话数据与 preview.7 兼容。

---

## v0.9.0-preview.7（预览版，未发布市场）

### 登录页：服务端账户，真正可用

- 新增 `ctm/auth.py`：用户名 + 密码注册/登录；PBKDF2-HMAC-SHA256（20 万次）+ 随机盐，
  常数时间校验；连续失败 8 次锁 15 分钟。
- 新增迁移 `005_auth.sql`（`local_accounts` / `auth_sessions`），`SCHEMA_VERSION` 4→5；
  单实例单所有者账户（`id=1`），账户与会话跨浏览器、跨手机可用。
- 会话：随机 token 放 HttpOnly + SameSite=Lax Cookie（30 天），库里只存 SHA-256，
  登出即删、过期自动清理。
- 新增 API：`GET /auth/status`、`POST /auth/register`、`POST /auth/login`、`POST /auth/logout`；
  登录页首屏按服务端状态选择「新手教程 / 登录 / 已登录」，不再使用 localStorage 演示账户。
- 登录/注册成功自动跳转「同行空间」状态页；已登录卡片提供进入与退出。
- 新增管理员命令 `/ctm reset-auth confirm`：忘记密码时删除账户与会话（不动记忆数据）。
- 移除「演示模式」「GitHub / AstrBot 面板」占位按钮与本地明文/哈希账户逻辑。
- 新增 `tests/test_auth.py`（哈希、注册、登录、过期、防爆破、单账户）；全量 327 项。

---

## v0.9.0-preview.6（预览版，未发布市场）


### 登录页：首次进入引导创建本地账户

- 第一次打开（本地没有账户）自动进入 3 步新手教程：欢迎与能力介绍 → 创建账户 → 完成；
  之后打开直接进入登录页，可通过「跟着教程创建账户」重新进入。
- 创建账户只需要**用户名 + 密码 + 确认密码**，不绑定邮箱、不发送验证码、没有「申请内测」入口。
- 账户只保存在浏览器 `localStorage`（用户名 + SHA-256 哈希，明文密码不落盘）；
  登录时本地校验，演示环境无网络请求，真实鉴权仍由 AstrBot 面板负责。
- 教程可「稍后再说」，本会话不再重复弹；字段校验、密码显隐、错误抖动、完成态检查标记齐全。
- 同步更新文案与页脚：去除邮箱/内测表述，改为「本地账户 · 无需邮箱」。

---

## v0.9.0-preview.5（预览版，未发布市场）


### 新增登录页（插件页面）

- `pages/login/`：登录页 + 样式 + 交互，AstrBot 会按 `pages/<name>/index.html` 自动发现，
  无需改 metadata、无需构建、无外部 CDN / 字体 / 图片。
- 视觉按 Linear 设计规范落地：近黑分层背景、低饱和紫/薄荷渐变、1px 描边、精确字距、
  克制的 aurora 与星座动效；桌面双栏、≤1024 单栏、≤560 手机布局。
- 交互：字段校验与错误态、密码显隐、记住登录、提交 loading/成功态、SSO 与"忘记密码"
  均为演示反馈（不发送任何网络请求，真实鉴权由 AstrBot 面板负责）。
- 无障碍：label/aria-invalid/aria-live、键盘焦点环、`prefers-reduced-motion` 降级。

---

## v0.9.0-preview.4（预览版，未发布市场）


### M4 策略可视化

按 `docs/ROADMAP.md` §8 实现，页面「同行空间」新增只读「策略」分区。

- 新增 `ctm/strategies.py`：判定来源/结论分布、相似度分桶、最近原因链（含 character/expression 快照）、
  张力时间序列（`decision_json.relationship`）。
- 新增 `GET /strategies`、`GET /relation`；`GET /character` 沿用 M1。
- 新增唯一写接口 `POST /judge/override`：`{session_id, action}`，10 分钟 TTL、用掉即删、
  并发只生效一次（`Store.take_meta` 原子消费）、写审计（最近 20 条）；
  只覆盖下一轮判定，不跳过 `auto` 冷却，不做人格锁定。
- `decision_json` 增加 `relationship` 快照，供 `/relation` 与审计使用。

### 2026-12-08 问题报告修复

- **召回可观测（问题 3）**：新增 `INFO_RECALL`（短期）与扩展 `INFO_LONGTERM_RECALL`
  （hits / 注入 id / score / usage / cut / explored / query_sha），回答"这一轮到底召回了什么"。
- **注入同质化（问题 1）**：长期记忆增加字符 2-gram 近重复过滤（Overlap ≥ 0.82）、
  usage 负反馈（反复注入轻微降权）、以及"全部入选者都被用过时换入一条未使用候选"的探索位。
- **版本事实冲突（问题 2）**：同槽位只召回 `updated_at` 最新的一条；抽取提示词收紧
  `slot_key`（版本/模型/配置值等可替换属性必须给稳定槽位）。
- **proactive 串通道（问题 4.1）**：新增 `proactive.allowed_platforms` 平台白名单；
  自发送日志带 `session_id`/`platform`，拒绝非法 session，不再回退到"首个可用通道"。
- **标题回填（问题 5）**：补回归测试锁定幂等（第二次启动不再重写）。
- 新增测试 `tests/test_recall_bugfix.py`、`tests/test_strategies.py`；全量 317 项。

---

## v0.9.0-preview.3（预览版，未发布市场）


### M3 表达编排钩子

按 `docs/ROADMAP.md` §7 实现：只输出「表达意图」，不内置 TTS / 表情包 / 分段发送。

- `TurnDecision` 增加 `expression: dict | None`（`segment` / `soften` / `emoji_intent` / `reason`）；
  关闭时保持 `None`，`to_dict()` 不输出该字段。
- 新增 `ctm/expression.py`：由 persona 模式 + 角色状态推导——`comfort` → 软化并建议分段、
  `playful` → 允许表情意图、`serious` → 收敛；精力低（<0.4）建议分段、心情低（<0.4）建议软化。
- 通过 `event.set_extra("ctm_expression", …)` 暴露；宿主插件可注册
  `on_ctm_expression(expression, decision)` 接管实际表达，单个宿主异常只记 `WARN_EXPRESSION`。
- 新增配置组 `expression`（默认开启，可关闭）。

### 默认策略调整（按用户要求）

- `character.enabled`、`proactive.enabled`、`expression.enabled` 默认改为 **开启**；
  仍可在面板关闭，关闭时行为与旧版一致。
- `character.energy_decay_per_hour` 由 `0.06` 调慢到 **`0.02`**：空闲时每小时只掉约 2% 精力，
  睡眠恢复与深夜惩罚不变。
- 新增 `tests/test_expression.py`（映射、开关、宿主回调容错）；全量单测从 283 增至 297。

---

## v0.9.0-preview.2（预览版，未发布市场）


### M2 主动行为钩子（默认关闭）

按 `docs/ROADMAP.md` §6 实现。**默认关闭**，关闭时不建表、不扫描、不发送，行为与 v0.8.6 一致。

- 新增 `ctm/proactive.py`：`ProactiveIntent` + 候选收集（张力 / 未完成承诺 / 长期任务）+
  9 道闸门（启用 → 静音时段 → 会话 48h 有活动 → 静默 ≥8h → 两次主动间隔 → 每日上限 →
  精力门 → 置信度门 → 去重）+ 模板组装 + 可选润色（失败回退模板）。
- 新增迁移 `004_proactive.sql`（`proactive_intents`，`dedupe_key` 唯一），`SCHEMA_VERSION` 3→4；
  意图 30 天后清理，`plugin_meta` 记每会话 `last_sent_at`。
- 投递顺序：意图先落库（审计 + 去重依据）→ 宿主插件 `on_ctm_proactive_intent(intent)` 接管（`acked`）
  → 否则 `self_send=true` 时由 CTM `context.send_message` 只发回原会话（失败重试 1 次后 `skipped`）。
  宿主回调抛异常只记 WARN，降级为「只落库」，不影响主链路。
- 后台扫描任务（默认 10 分钟一次，`proactive.scan_interval_minutes`），随插件卸载限时取消。
- 新增只读路由 `GET /character`、`GET /intents` 与写路由 `POST /intents/ack`；
  新增命令 `/ctm intents`；`/ctm doctor` 在启用时追加可选「主动行为」项。
- 新增 `LogCode.PROACTIVE_*`；测试覆盖闸门矩阵、去重与 reload、宿主异常降级、
  `self_send=false` 时不调用平台发送、24 小时模拟不超每日上限。

## v0.9.0-preview.1（预览版，未发布市场）

### M1 角色状态层（默认关闭）

按 `docs/ROADMAP.md` §5 实现。**默认关闭**，关闭时不注入、不写 `decision_json`，与 v0.8.6 一致。

- 新增 `ctm/character.py`：`CharacterState`（`persona_key` 主键）+ 纯函数 `advance()`（清醒衰减 /
  睡眠恢复 / 心情回归基线 / clamp）与 `apply_turn()`（深夜扣精力、负情绪压心情、长消息轻微降精力），
  `time_context`（深夜/清晨/午休/下午/晚上 + 距上次交互）**派生不落库**。
- 新增迁移 `003_character_state.sql`（`character_state`），`SCHEMA_VERSION` 2→3；只增表不改旧表。
- 新增配置组 `character`（默认 `enabled=false`）：衰减/恢复速率、心情基线、睡眠时段、
  深夜惩罚、注入段上限 `max_inject_chars=60`。
- 注入：`on_llm_request` 追加独立临时内容块「角色此刻」，与长期记忆共用预算；
  预算不足整段丢弃（优先级最低：长期记忆先装）。
- `turn_logs.decision_json` 增加 `character: {energy, mood, time_context, reasons, persona_key}`。
- 新增命令 `/ctm character`、只读路由 `GET /character`；`/ctm doctor` 启用时追加可选「角色状态」项。
- 新增测试 `tests/test_character.py`（演进数学 / clamp / 跨天睡眠 / persona 隔离 / 迁移 2→4 /
  budget drop）与 `tests/test_injection_snapshot.py`（新开关关闭时注入逐字节不变）。

---

## v0.8.7-preview.1（预览版，未发布市场）

以 `v0.8.6` 正式版为基线开启下一轮预览。本版只同步版本号与文档，代码与 0.8.6 相同。

---

## v0.8.6-preview.6（预览版，未发布市场）

### 市场审查修正：不再改写 system_prompt

审查意见：`main.py` 每轮把决策块追加到 `req.system_prompt`，system 前缀随轮次变化，
破坏 provider 的 prompt 缓存命中。

- 新增 `_attach_temp_part()`：统一用 `TextPart(text=...).mark_as_temp()` 挂到
  `req.extra_user_content_parts`（与长期记忆同一路径），不进历史、不改 system prompt。
- 决策块与长期记忆块都改走该入口；`_inject_longterm` 的 system_prompt 兜底删除。
- 全仓不再有 `req.system_prompt =` 赋值；DESIGN 不变式 I1 同步更新。
- 新增测试：`on_llm_request` 后 `system_prompt` 原样、注入出现在临时内容块里。

---

## v0.8.6-preview.5（预览版，未发布市场）

按 `v0.8.6-preview.3-复核.md` 修 P1-1/P1-2/P1-3（真机验证：媒体轮窗口、尾部防抖、组件归一化均已生效）。

### P1-1 基础窗口过小在自检里可见

- `/ctm doctor` 的「消息聚合」项：`aggregation_debounce_seconds < 3s` 时降级为 `[!!]`，
  修复提示写明「面板调到 5–6s，媒体轮不受影响」。
- 启动 WARN 保留；**不自动改用户配置**（避免覆盖手动设置）。

### P1-2 能看到"并了几条"

- 新增 `Diag.aggregation_followers` 与 `INFO_AGGREGATION_MERGED` 日志：每被并进一轮一条，
  线上直接 `grep INFO_AGGREGATION_MERGED` 就能数合并量，不用再靠 ENTRY/DECISION 反推。
- 自检聚合项显示「本次运行已并 N 条」；状态页「消息聚合」一行也带上已并条数与媒体轮窗口。

### P1-3 占位文本不再污染判定与标题

- 新增 `is_media_placeholder()`；`heuristic()` 遇到 `[图片×N]` 直接按延续处理、
  `similarity=0.0`，不再出现「两条占位字面相同 → 1.00 明显同一件事」的空依据判定。
- `TopicStateMachine.title_for()` 对占位文本返回「图片消息」，纯图新话题不再叫 `[图片×3]`。
- 标题回填：`图片 N` / `图片×N` / `new` 视为待回填；没有摘要时退化为「图片消息」。

### 测试

- 新增占位判定/标题/回填、自检小窗口告警、follower 计数与 INFO 日志用例。
- 全量 **234 项 OK**（纯标准库 `skipped=24`）。

---

## v0.8.6-preview.4（预览版，未发布市场）

解决「`/ctm doctor` 全绿但功能没实现」这一类问题。

### 新的思路：固定项证明接线，闭环项证明产出

固定项（入口/白名单/handler/DB/聚合/版本）只能证明"接上了"；历史上三次全绿事故
（v0.4.0 handler 误绑、plugin_set 静默丢弃、图片组件 `type` 是枚举导致 `media_count`
恒 0）都是"接线对、行为没发生"。本版给自检增加一个**可选**的「功能闭环」项：

- `ctm/observability.py`：`Diag` 新增 `features` / `feature_last` 计数与 `mark(name)`，
  记录每个能力最近一次真的产出。
- 埋点：媒体识别（`media`）、聚合真合并（`aggregation_merge`，单条不算）、
  短期召回（`recall`）、长期召回（`lt_recall`）、摘要写回（`summary`）、
  空文本跳过（`empty_text_skip`）。
- `selfcheck._check_effect()`：累计入口 ≥ `EFFECT_MIN_ENTRIES`(5) 才出现，展示
  "媒体 N / 合并 M / 短期召回 R / 长期召回 L / 摘要 S / 空文本跳过 K"；
  命中以下情况降级为 `[!!]`：
  1. 空文本跳过 ≥ 3 却从未识别出媒体（组件类型/消息链不匹配）；
  2. 入口 ≥ 20、聚合开着却从未合并过任何一轮（窗口太小或消息链异常）。
- 固定项仍是 6 项（遵循 ROADMAP 契约），闭环项只在有样本时追加。

### 为什么这样能防住"全绿但不实现"

- 单测证明不了平台细节（真实组件是 `ComponentType.Image` 枚举），所以同时补了
  真实对象接线测试；
- 静态检查证明不了功能真的跑过，所以用运行期计数对账：`空文本多 + 媒体 0` 这种
  组合就是本次 bug 的指纹；
- 判定门槛保守（≥3 / ≥20），避免冷启动误报。

### 测试

- 新增 `tests/test_v086_effect.py`（10 项）：计数与重置、样本不足不显示、
  正常/两类告警、聚合关闭不误报、`on_merge` 回调。
- 全量 **227 项 OK**（纯标准库 `skipped=23`）。

---

## v0.8.6-preview.3（预览版，未发布市场）

按 `ctm-聚合窗口策略报告-2026-12-03.md` 落地「文本短窗、媒体长窗」。

### 问题修复：含媒体轮次不再共用文本窗口

真机实测连发间隔中位 5.2s、p75 23.6s（相册 16–25s），而旧实现里窗口在轮次创建时
定死、follower 不延长，且媒体轮与纯文本共用 2s 基础窗口 —— 相册必然一图一轮。

- **尾部防抖**：`_next_wait()` 的安静期从**最后一条**消息（`last_at`）算，每来一条重新计时；
  总上限仍从**第一条**（`created_at`）算，防止用户一直发永不结算。
- **媒体轮独立窗口**：新增 `aggregation_media_window_seconds`（默认 20s）与
  `aggregation_media_max_wait_seconds`（默认 60s）。含图片/文件的轮次走这组值，
  不跟自适应节奏、不受文本总上限限制；文本轮中途来图会自动升级为媒体轮。
- **基础窗口默认 2 → 5s**：真机上 76% 的连发间隔 > 2s，2s 等于没开聚合；
  纯文本首响只多 3s，而一次判定本来就要约 6s。
- owner 等待超时跟随本轮上限（媒体轮 60s + 宽限），避免 60s 上限被提前放行。
- 启动时若基础窗口 < 3s，打 WARN 提示调到 5–6s（含媒体轮不受影响）。
- 自检的「消息聚合」项现在会显示「媒体轮 20s/上限 60s」。

### 测试

- 新增媒体窗口用例：媒体轮窗口、文本轮窗口、文本轮中途来图升级、尾部防抖与总上限优先。
- 全量 **217 项 OK**（纯标准库 `skipped=23`）。

---

## v0.8.6-preview.2（预览版，未发布市场）

按 `ctm-多图修复复核-2026-12-03.md` 修两处"代码对了但真机没生效"，并完成更名。

### 问题修复：真实组件识别（根因）

真机上 `media_count` 恒为 0，因为 AstrBot 真实组件的 `type` 是 `ComponentType.Image`
这类**枚举**、`.value` 是首字母大写的 `"Image"`；此前 `str(getattr(c, "type"))`
得到 `"ComponentType.Image"`，永远匹配不上小写的 `MEDIA_TYPES`。

- `ctm/perception.py`：新增 `component_type()` 统一归一化（枚举取 value、转小写），
  `media_components()` 改用它；新增 `component_types()` 供日志诊断。
- `ctm/aggregation.py`：`_append_extra_components()` 同样改为归一化比较，
  避免 `ComponentType.Plain` 被当成"非纯文本"重复塞进 owner 消息链。
- 新增真实组件测试（能 import AstrBot 才跑，否则 skip）：`Image`/`Plain` 的识别、
  纯文本 follower 不会被重复追加。纯标准库 CI 仍为 skipped。

### 可观测性

- 三处空文本跳过（`empty_text` / `empty_after_aggregate`）的日志增加
  `media_count=` 与 `component_types=[...]`，下次发图直接能判定是"平台没带图上来"
  还是"类型对不上"。

### 配置

- **旧默认值自动升级**：已保存配置里的 `aggregation_max_wait_seconds=12` /
  `aggregation_adaptive_max_seconds=6` 是 v0.8.6 之前的默认值，会盖住新默认并让
  图片连发被 12 秒硬上限切成一图一轮。`load_config()` 现在仅在**两项都精确等于旧默认值**
  时升级到 30/15；面板里改过任一项则保持原值。

### 表情包过滤

- `is_sticker()`：`summary`/`sub_type`/`_type` 含表情特征（`表情`、`sticker`、`mface`）
  的图片不计入媒体，避免 30 秒窗口把斗图表情塞进同一轮；取不到特征时按普通图片处理。

### 更名

- 插件显示名：`与你的记忆相伴`（`metadata.yaml display_name`，原「对话认知中枢 · 长期记忆」）。
- 状态页标题：`同行空间`（`pages/status/index.html` 的 `<title>` 与页头）。
- README / DESIGN 标题同步；内部包名、路由、数据库路径**未改**，升级不丢数据。

### 测试

- `tests/test_v085_media.py` 增加组件归一化、表情包过滤、真实组件接线、旧配置升级用例。
- 全量 **211 项 OK**（纯标准库 `skipped=23`，其中 3 项是真实组件测试）。

---

## v0.8.6-preview.1（预览版，未发布市场）

预览版版本号改为 `v0.8.6-preview.1`（semver 预发布：低于将来的 0.8.6，高于市场版 0.8.5）。
基于市场版 `v0.8.5` 继续修 2026-12-02 两份真机报告：多图不聚合（P1）与记忆召回/长期记忆问题（P1/P2）。

### 问题修复：多图不聚合（P1）

真机现象：用户连发多张照片，助手一张一张回复，图片完全不进话题/记忆。根因是**纯图消息的文本
是空串**，而插件把"没有文本"等同于"没有消息"，在三处入口各 `return` 一次：

1. `main.py` 主入口 `empty_text`：在 `aggregation.accept()` 之前就返回，纯图永远进不了聚合器；
2. 聚合后重感知的 `empty_after_aggregate`：合并后文本仍空，再挡一次；
3. `_fallback_decision()` 兜底路径：同样放弃。

聚合器本身的图片通路（`Round.extra_components` → `_reconstruct()` 追加回 owner 消息链）是好的，
缺的只是入口判定。修复：

- `ctm/perception.py` 新增 `MEDIA_TYPES` / `media_components()` / `media_placeholder()` /
  `with_media_placeholder()`；`PerceptionSignal` 增加 `media_count` 字段；
- 三处闸门改为「无文本**且**无媒体」才跳过；
- 纯媒体消息补占位文本 `[图片×N]`（写回 `event.message_str`），让话题判定、标题、摘要、情绪都
  拿得到输入；图片链不动，仍由聚合器带给下游；
- 聚合窗口默认值放宽：`aggregation_max_wait_seconds` 12 → **30**、
  `aggregation_adaptive_max_seconds` 6 → **15**（真机图片事件间隔实测 16–25s，旧上限会把同一轮
  图片硬切成两轮）。`aggregation_debounce_seconds` 默认仍 2.0，真机现值 5.0 不变。

### 问题修复：记忆召回同质化与长期记忆口径（P1/P2）

真机 42 轮里 38 轮注入完全相同的 4 条（其中 3 条是「烦死了」「气死我了」），
版本类事实五条并存互相打脸，长期记忆召回完全不可观测。修复：

- `ctm/memory_store.py`：`usage` 从"用得越多权重越高"改为**衰减**
  （`1/(1+recall_count/5)`）；情绪显著性过相关性门控
  （`salience * (0.3 + 0.7*relevance)`）；短于 8 字的情绪句直接不进候选。
- `ctm/longterm/manager.py`：有槽位时 `_dedupe_hash` **不再把 content 算进 hash**
  （槽位即身份，换措辞也落到同一行覆盖）；版本类事实自动推导 `plugin_version` 槽位；
  易过期事实（版本/配置）写 `expires_at`，默认 7 天（`FACT_TTL_DAYS`）；
  否定极性改为"同一谓词被翻转"才覆盖（与否定词相邻的 2-gram 需在另一句出现）。
- `ctm/store.py`：新增 `cleanup_command_topics()`，启动时把 `ctm doctor` / `ctm purge …`
  这类指令残句话题归档并从话题栈移除（幂等）；`main.py` 启动时调用并记日志。
- `ctm/observability.py` + `main.py`：长期记忆注入记 `INFO_LONGTERM_RECALL`
  （字符数/预估 token），并把 `lt_recall` 写进下一轮 `decision_json`，召回首次可查。
- `ctm/perception.py`：去前缀指令识别要求第二个 token 是已知子命令，
  「ctm 是什么插件」「topicweave 好用吗」不再被误判成指令。
- `ctm/enums.py`：`POPPED` 改名 `POPPED_LEGACY`（只兼容旧库字符串，不再作为状态写入）。

### 兼容性

- 已保存配置不会被默认值覆盖：面板里仍是旧值的实例需要手动把两个上限改大（或恢复默认）。
- 纯表情包/斗图仍会进聚合并计入 `[图片×N]`，暂未按 sticker 过滤（已知限制）。

### 测试

- 新增 `tests/test_v085_media.py`（12 项，纯标准库，可进 CI）：媒体识别、占位文本、三图连发合并、
  图文混发保留、空文本无媒体仍跳过、窗口默认值与 schema 一致性。全量 **202 项**。

---

## v0.8.5（正式版，市场可装）

把 `v0.8.0-preview.3` 的内容转正发布，版本号跳过中间号（0.8.1–0.8.4），便于市场识别更新。

### 内容

- 回溯整栈定位（多级栈一次回到正确话题）+ 三道防抖护栏；
- 话题栈 8 层上限、启动裁剪、`popped → archived` 迁移（救回孤儿话题）；
- 长话题分块摘要、会话缓存 LRU、话题栈深度自检；
- 否定极性翻转覆盖旧记忆、去前缀指令（`ctm doctor`）不再建话题；
- 预览期两轮真机报告里 B1/B2/B3 与 P3-1/P3-2 的修复全部包含在本版。

### 说明

- 本版**不含**多图聚合修复：那条修正在 `preview` 分支继续开发（下一版 `v0.8.6`）。

---

## v0.8.0-preview.3（预览版，未发布市场）

按真机测试报告（2026-11-30）修 3 个 P1/P2 与 2 个 P3。

### 问题修复

- **B1 话题栈无上限**：`soft_boundary()` 只压栈不出栈，长会话的栈会一路长到该会话的全部
  历史话题（真机 QQ 会话 11 层），回溯一旦命中早期话题就一次弹掉十几层。
  新增 `topic_state.TOPIC_STACK_LIMIT = 8`：软切后超出即丢弃最早节点（它们早已 `archived`，
  摘要不受影响）；`load()` 对旧长栈同样截断并在下次保存时落库。
- **B2 `popped` 是死状态**：回溯弹栈写 `popped`，但全仓没有任何读取方，而
  `list_topics()` 默认只查 active/archived —— 真机上 9 条真实话题因此从状态页和
  `/ctm topics` 消失。现在弹栈改标 `archived`；新增 `Store.migrate_popped_topics()`，
  插件启动时把旧库里的 `popped` 一次性迁回 `archived`（真机 9 条自动救回）；
  `list_topics()` 默认仍包含 `popped`，兼容未迁移或回滚到旧版的库。
- **B3 多级弹栈只归档栈顶**：`pop_to_previous()` 改为返回被弹节点列表，
  `_maybe_backtrack()` 记 `popped=N`；中间层节点在它们各自那次软切时就已归档并生成过摘要
  （`turn_logs` 没有 `topic_id`，事后无法重建），因此仍只为栈顶记一次摘要，行为已在
  代码注释与本文件写明。
- **P3-1 否定极性不覆盖**：`_should_overwrite()` 增加极性判定。
  「用户喜欢喝咖啡 → 用户不喜欢喝咖啡」「已开启 TLS → 已关闭 TLS」现在会覆盖旧值，
  不再把翻转后的错误事实留在库里。
- **P3-2 去前缀指令被当普通消息**：AstrBot 的 `waking_check` 在进入插件前就剥掉了唤醒前缀，
  插件里看到的是 `ctm doctor`。`Perception._looks_like_command()` 增加指令名识别
  （`ctm` / `topicweave` / `话题织机`），不再用指令建话题。

### 可观测性

- `/ctm doctor` 的数据库项现在会显示「最深话题栈 N 层」，超过 `TOPIC_STACK_LIMIT` 时
  该检查降级为 `[!!]` 并给出修复提示（不再静默）。

### 测试

- 新增 `tests/test_v083_fixes.py`（13 项）：栈上限与旧长栈截断、弹栈状态与 `popped` 迁移、
  去前缀指令识别、极性覆盖、自检栈深告警。

---

## v0.8.0-preview.2（预览版，未发布市场）

修 v0.8.0-preview.1 回溯接线的三处问题。

### 问题修复

- **多级栈回溯会回到错误话题**：`should_pop_back` 在整条栈里找最相似的旧话题，
  但 `pop_to_previous` 固定只弹栈顶一层。栈深 ≥3 时，第一轮会停在"被弹话题的上一层"，
  与命中话题不符，且把中间话题当成被替换话题归档。
  现在新增 `backtrack_target()` 返回命中下标，`pop_to_previous(target_index=...)`
  一次弹掉目标之上的所有节点，任意深度都能一步回到正确话题。
- **回溯缺少防抖护栏**：刚软切到新话题、下一句与旧话题略微相似就会被立刻弹回，
  两个话题之间来回跳。`backtrack_target()` 增加三道护栏：
  1. 当前话题上至少待过 `BACKTRACK_MIN_TURNS`（1）轮；
  2. 旧话题相似度必须比当前话题高 `BACKTRACK_MARGIN`（0.15）；
  3. 距上次切换不足 `switch_cooldown_seconds` 时，余量收紧到
     `BACKTRACK_MARGIN_IN_COOLDOWN`（0.30），要求更明确的证据。
  另外补齐了与软切一致的跳过条件（指令消息、粘性命中、新意图标记）。
- **CI 没有覆盖开发分支**：`.github/workflows/test.yml` 的 `push` 只监听 `main`，
  而预览版开发都在 `preview`，等于推送不跑测试。现改为 `[main, preview]`。
- **适配器调用吞掉真实异常**：`ctm/adapters/_discovery.py::call_first` 原来把任何
  `TypeError` 都当成"签名不符"并静默换下一个候选名，方法内部抛的 `TypeError`
  会被掩盖。现在先用 `inspect.signature().bind()` 判定签名，签名匹配后再调用，
  内部异常统一转成 `AdapterUnavailable` 上报。

### 测试

- 新增 `tests/test_v082_fixes.py`：多级栈一次回溯到位、三道护栏各自生效、
  适配器签名匹配与内部异常上报。

---

## v0.8.0-preview.1（预览版，未发布市场）

补齐 `ctm-改进清单.md` 之外的工程/能力缺口（此前 HANDOVER §10 的已知缺口）。

### 回溯接线（DESIGN GAP-2 A 方案）

用户明显说回更早的话题时弹栈恢复：`TopicStateMachine.should_pop_back` 判定（当前话题相似度低、
更早话题相似度高），`main._maybe_backtrack` 在判定前执行 `pop_to_previous`，并把被弹下的旧话题
纳入归档摘要，避免内容丢失。仅 `auto_switch_enabled` 且栈深 ≥2 时生效。

### 会话级缓存上限（LRU）

新增 `ctm/bounded.py`：`bounded_put` / `bounded_add` 给 `_recent` / `_last_assistant` /
`_turn_buffer` / `_topic_disabled` 加 512 条上限，超出淘汰最早插入的会话，避免长期运行内存无限增长。

### 长话题分块摘要

`archiver._generate_summary`：对话超过 `SUMMARY_CHUNK_CHARS`（3000 字）时按块摘要，再合并成
四段式摘要（`build_merge_prompt`）；`TRANSCRIPT_MAX_TURNS` 提到 60 / 12000 字，超长话题早期
细节不再被直接截断丢弃。

### 记忆适配器（可插拔后端）

`ctm/adapters/` 从骨架补成可用实现：
- `SQLiteAdapter`：委托本地库（基准实现）；
- `LivingMemoryAdapter` / `MemoryCompanionAdapter`：通过 `context.get_all_stars()` / `star_map`
  发现目标插件并调用其公开方法，找不到或调用失败抛 `AdapterUnavailable`；
- `create_adapter`：探测健康后自动回退 SQLite，并记 `WARN_ADAPTER_FALLBACK`。
注：当前主链路仍直接用内置 SQLite，适配器为可选后端（配置 `adapter.backend`）。

### 新建对话保留人格

`_auto_new_conversation` / `manual_new_topic` 新建对话前读取当前 `persona_id` 并传给
`conversation_manager.new_conversation`，避免切换后回落默认人格。

### 召回移入线程池

`LongTermMemory.recall` 用 `asyncio.to_thread` 执行同步 SQLite 读，避免大库阻塞事件循环
（仍保留 `recall_timeout_ms` 超时兜底与单一预算 `max_tokens`）。

### 状态页支持写操作

`web_api` 新增 4 个 POST 路由：长期记忆 标过期 / 删除、短期记忆 删除 / 修正；状态页「最近长期
记忆」表加「操作」列（`apiPost`），页脚注明仅管理员可写。

### CI

新增 `.github/workflows/test.yml`：Python 3.12，跑静态检查 + 纯标准库单测子集（无 AstrBot
时约 20 项接线层用例跳过）。

### 测试

- 新增 `tests/test_v080_features.py`（13 项）：分块摘要、适配器、回溯弹栈、会话缓存上限。
- 全量 **151 tests OK**（含 AstrBot 0 skipped；纯标准库 skipped=20）。

## v0.7.3

文档版本，代码与配置与 v0.7.2 完全相同。

### 文档

- README 状态行标明稳定版与预览版（`preview` 分支）的关系。
- 新增「预览版」章节：面板「从链接安装」粘完整链接（`…/tree/preview` 或 `…/preview.zip`）、
  已装同名插件不用卸载、半截链接会报「请输入有效的 Git 仓库链接」、回滚到 `main` 的方法。
- 发这一版是为了让市场能识别到更新：市场线上一版是 0.5.2，稳定版代码仍是 v0.7.2。

---

## v0.7.2

v0.7.1 整体测试报告（外部 `ctm-v0.7.1-整体测试报告.md`）的两条 P1/P2 修正。

### 修复：历史脏标题无法自然回填（P1）

v0.6.1 的标题回填只在**归档时**触发；在它之前已归档的话题（真机 id=9/12/13/14，标题以 `…` 结尾）永不经过归档路径，永远补不上。新增**一次性启动迁移**：`Store.list_topics_needing_title_backfill()` 扫出「标题以 `…`/`...` 结尾或为空、且 summary 非空」的话题，用 `backfill_dirty_titles()` 逐条回填（幂等）。已用真机真实数据验证 4 条全部转成干净标题：

```
id=14 '冷脸萌平常的时候 ᗜ - ᗜ 冷…' -> '用户发来「？」，要求查看之前的消息'
id=13 'https //nvidiane…'          -> '睡前闲聊中用户刷 X 看到"黄仁勋恢复任命"新闻'
id=12 '终于脱离苦海了 累死我了 下课了…' -> '围绕高三生的作息与健康做陪伴式督促'
id=9  '最新研究发现 人类可能是一种失控…' -> '围绕高三生参加高考体育会考后的疲劳'
```

### 修复：merge 覆盖不对称，简略新句会冲掉更全的旧句（P2）

v0.7.1 的「合并覆盖旧值」对长度不敏感：`助手部署在 /vol1 路径，端口 6185，已开 TLS` 会被
更短的 `助手部署在 /vol1 路径` 覆盖，丢掉端口与 TLS。现在加护栏 `_should_overwrite()`：
新内容更短且**没有引入旧内容缺的「值」**（路径/版本/数字）时**不覆盖**，只累加证据；
等长或带来新值时仍覆盖（`/vol1→/vol2` 这类纠正照旧生效）。

### 测试

- 新增 `tests/test_v072_fixes.py`（7 项）：脏标题回填 + 幂等、覆盖护栏正反例。
- 全量 **138 tests OK**（含 AstrBot 时 0 skipped）。

## v0.7.1

v0.7.0 复核报告（外部 `ctm-v0.7.0-复核.md`）的修正。

### 修复：合并命中时静默丢弃新值（问题 5 的正确性隐患）

v0.7.0 的同义合并只 `evidence_count+1`，**不更新 `content`**：「助手部署在 /vol1 路径」与
「助手部署在 /vol2 路径」（Overlap 0.80）会被合并，但内容永远是旧的 `/vol1`，写错的事实
无法被纠正。现在合并时若内容不同，用**新证据覆盖 `content`**，并在 `lt_audit` 里记录
`overwrote=true`。

### 加固：`/ctm purge` 命令层管理员校验（问题 8）

复核报告指出 `commands.purge()` 无 `is_admin` 判断。**实际入口 `main.py:on_command()`
已统一校验管理员**（所有 `/ctm` 子命令都先过 `is_admin()`，非管理员直接拒），所以并非
可被任意成员触发；但清理不可恢复，本版仍按纵深防御在 `purge()` 内**再加一道 `is_admin`
校验**（与 `export()` 一致），并把操作者 ID 记进日志。

### 改进：标题在标点处收尾，不再 24 字硬截切断词（可选）

新增 `_clip_title()`：标题超长时优先在 `，。、；：！？` 处收尾，避免「连续三小时英语」被切成
「连续三小时英」。

### 遗留修正：兜底路径相似度改用 Overlap

`verdict=None`（判定关闭/失败）时，`TopicStateMachine` 的软边界/回溯判定以前用
`topic_similarity` 的 Jaccard，中文长标题对短句 ≈0 → 会每 `min_turns_before_switch` 轮
误判软切。现在兜底改用 Overlap（`textsim.containment`），与 `topic_judge` 同口径。

### 测试

- 新增 `tests/test_v071_fixes.py`（7 项）：合并覆盖旧值、purge 管理员门、标题标点收尾、
  兜底 Overlap 不误切。全量 **131 tests OK**。

## v0.7.0

收尾改进清单剩余的 5 项（问题 3 / 5 / 8 / 9 / 11）。

### 问题 3：短消息一刀切 → 按「最近消息重叠」判延续

`ctm/topic_judge.py` 的 `heuristic()` 新增 `recent` 上下文：短句（≤`short_message_length`）
与「话题标题 + 摘要」没有字面重合时，再看它是否与**最近几条用户消息**高度重合
（Overlap ≥ `sim_continue`）。用户把一句话拆成多条短消息发时，这类句子现在直接判
延续，不再每句都下沉给模型；对不上任何上下文时仍交模型（保守）。

### 问题 5：同义条目堆叠 → 相似度合并

`ctm/longterm/manager.py` 在精确 hash 与兜底槽位都没命中后，再扫同作用域同类型条目，
用字符 2-gram Overlap（阈值 `SIMILAR_MERGE_THRESHOLD=0.72`）找「几乎同义」的一条，
合并 `evidence_count` 并取较高置信度，而不是另起一行。
例：「已装 v0.4.2 + meme_manager 5.2.5」与「助手环境已装 v0.4.2 与 meme_manager 5.2.5」
现在会合并成一条。

### 问题 8：测试会话污染 → 前缀清理 + 探针跳过

- 新增 `/ctm purge <会话前缀>`（管理员）：按 `session_id` 前缀删除该前缀下的
  会话 / 话题 / 话题栈 / 记忆 / 关系 / 决策日志（`Store.purge_sessions`）。
- 长期记忆抽取跳过含 `probe` / `dsh_test` 的测试会话，避免污染统计。

### 问题 9：缺诊断入口 → `/ctm why`

`Cognition.decide()` 把话题判定的可解释字段（`judge_verdict` / `judge_source` /
`judge_similarity` / `judge_reason`）写进 `TurnDecision.to_dict()`，随 `turn_logs` 落库。
新增 `/ctm why`：一屏回放本会话上一轮的话题动作、判定来源、相似度与理由。
（`/ctm stale` 已在 v0.6.0 提供。）

### 问题 11：双通道各自管预算 → 单一预算

`on_llm_request` 先确定本轮短期记忆用量（`decision.estimated_tokens`），把
`总预算 - 已用` 作为剩余额度传给 `LongTermMemory.recall(max_tokens=...)`。短期记忆为空时
长期记忆可以用满总预算，不再出现「一处空、一处满」；`max_tokens=0` 时长期记忆不注入。
（两块仍分别渲染：短期进 `system_prompt`，长期进临时内容块，以免长期记忆落进历史。）

### 测试

- 新增 `tests/test_v070_improvements.py`（10 项）：短消息上下文判定、同义合并、
  测试会话识别/前缀清理、`/ctm why` 判定字段与命令输出、共享预算。
- 全量 **124 tests OK**。

## v0.6.1

v0.6.0 的三处「新代码没跟真实数据/真实运行形态对齐」的修正（核查报告见外部
`ctm-v0.6.0-新增问题.md`）。

### 修复：标题回填会把标题写成 `在解决什么**`（数据污染）

v0.6.0 的 `_title_from_summary()` 用 `在解决什么[：:]` 匹配小节名，但真实摘要带
Markdown（`**在解决什么**\n…` 或 `**在解决什么**：…`），正则失配后退回首行，
把 `在解决什么**` 当标题。现在逐行剥 Markdown 修饰再取正文，并加两道护栏：

- 候选里仍含 `*` / `#` / 反引号、或太短，**宁可放弃回填也不写脏标题**；
- 回填产物不再以 `…` 结尾（否则下一轮归档又判定「需要回填」，每轮反复重写标题）。

已用真机 id=12/13/14 的真实摘要验证：回填结果从 `在解决什么**` 变为可读标题。

### 修复：换成 Overlap 系数后阈值未重标定（判定悄悄变严）

`sim` 从 Jaccard 换到 Overlap 后数值整体抬高，但 `sim_continue=0.5` / `sim_new_topic=0.12`
还是 Jaccard 时代的旧值 → 延续捷径够不着、无关消息也下沉 LLM。现在按 Overlap 重标定：

- `judge_sim_continue` 0.5 → **0.4**（更多清晰延续走零成本捷径，省模型额度）；
- `judge_sim_new_topic` 0.12 → **0.2**（无关长消息可直接判新话题，不再白问模型）。

改的是**默认值**；真机已保存配置不受影响，需在面板手动改成 0.4 / 0.2 才生效。

### 修复：turn_logs 清理计数在内存里，重载归零

v0.6.0 用 `self._logged` 计数，每 100 轮才清理一次；插件 reload 后计数归零，频繁
重载会导致 turn_logs 一直不清。现在改为**距上次清理 > 24h 才清理**，上次清理时间
持久化到新增的 `plugin_meta` 表（schema v2，`002_plugin_meta.sql`），重载不再归零。

### 测试

- 新增/更新 `tests/test_v060_improvements.py`（20 项，含 Markdown 真实格式标题回填、
  plugin_meta 读写、`_log_turn` 持久化清理时间）；全量 **114 tests OK**。

## v0.6.0

### 修复：长期记忆自动抽取从未生效（静默 NameError）

`on_llm_response` 里 `_observe_longterm()` 把未定义的 `user_text` 传给了
`observe_turn()`，每次都被 `except Exception` 吞掉——所以长期记忆**只有手动
`/ctm` 或 `memory_save` 工具保存的内容**，自动抽取一直是坏的。本版改回
`event.message_str`，并加了回归测试。

### 修复：中文启发式相似度对长标题几乎恒为 0（问题 1）

`topic_judge.similarity()` 用 2-gram Jaccard，分母是「并集」：话题文本（标题 +
摘要）几十上百字，待判短句只有 8~20 字，并集被长文本撑大，实测常落在
0.00~0.05，`sim_continue=0.5` 永远达不到 → 同话题捷径失效、全部下沉给 LLM 再撞限流。
改用 Overlap 系数 `|A∩B| / min(|A|,|B|)`（短边做分母）：短句里每个命中的 2-gram
按比例计分，清晰的字面延续能直接判 continue，省下模型判定额度。

### 新增：长期记忆 stale 通道 + `/ctm stale`（问题 2）

- `lt_memories.status` 新增 `stale` 态（召回/页面/统计一律排除）；`mark_stale()`
  给单条记忆打 stale 并落 `lt_audit(action="stale")`。
- `_fallback_slot()`：没有显式 `slot_key` 的 `key=value` / `key: value` 事实，取
  等号前键名做兜底槽位 → 同键新值**覆盖旧值**，不再"两条并存、都 evidence_count=1"。
- `/ctm stale list` 列出疑似过期的配置/版本类事实，`/ctm stale mark <id前缀>` 标 stale。

### 修复：召回词面项对标识符/中文恒为 0（问题 4）

`retriever.tokenize()` 把 `judge_min_message_length` 当成一个整 token，自然语言查询
永远撞不上。现在按 `_`、`.`、驼峰边界切成 `judge`/`min`/`message`/`length` 片段，
用户提到任意片段即可命中配置类事实。

### 修复：情绪为 0 仍写 episode（问题 6）

`_detect_episode()` 在 `emotional_salience == 0` 时即使粘性命中也跳过，不再写
「情绪 +0.00」的噪音情节。

### 修复：turn_logs 无限增长（问题 7）

归档 worker 每记 100 轮调用一次 `purge_turn_logs(now - 30天)`，决策日志不再无限膨胀。

### 修复：话题标题是消息截断（问题 10）

摘要生成后，若标题以 `…` 结尾 / 为空 / 占位，用摘要「在解决什么」段回填一个可读标题。

### 测试

- 新增 `tests/test_v060_improvements.py`（15 项）：containment、fallback slot 覆盖、
  stale 通道、标识符切分召回、episode 跳过、标题回填、turn_logs 清理。

## v0.5.2

### 修复：热重载后页面/自检读到旧实例、以及数据库初始化不自愈

真机升级 v0.5.0 时同时踩到两个问题：

1. **页面 API 钉住旧实例**：`register_page_api` 只在首次加载时注册路由，路由闭包
   持有的是当时的插件实例；重载后新实例起来了，页面/自检却一直显示旧实例的状态
   （看起来"升级没生效"）。现在路由每次请求都通过 `active_plugin()` 解析当前实例，
   重载后立即反映真实状态。handler 依旧是类方法，不依赖这个指针。
2. **数据库初始化失败后不自愈**：旧实例还占着 SQLite 时，新实例 `PRAGMA
   journal_mode=WAL` 会立刻 `database is locked`，`initialize()` 放弃后插件整个
   会话周期都是"库不可用"，只能再重载。现在：
   - `busy_timeout` 在切 WAL **之前**设置，WAL 失败按 0.2/0.4s 重试 3 次；
   - `Store._require()` 惰性重连：下一条消息走到任意 DB 操作时会再试一次并补上；
   - 锁改为 `RLock` 以支持在持锁块内重连。

### 测试

- 新增 `Store` 自愈用例（未初始化/关闭后继续使用都会自动重连）。
- 全量 **94 tests OK**。

## v0.5.1

### 修复：卸载（reload / 热更新）可能永久卡住

真机部署 v0.5.0 时暴露：`terminate()` 里 `await archiver.stop()` / `await lt.close()`
如果 worker 正卡在 provider 请求里，`await worker` 可能永不返回；而 AstrBot 的
`reload` 是在持有插件管理锁的情况下等 `terminate()`，于是**所有**插件管理接口
（reload / 禁用 / 更新）一起挂死，只能重启进程。

- `terminate()` 一律限时：归档 6s、长期记忆 3s，超时只记 WARN 并继续；
  同步清理（checkpoint/关连接）异常也只记日志 → 卸载一定能在 ~10s 内返回。
- 拆出 `_await_bounded` / `_sync_bounded` / `_close_store`，便于单测与复用。
- 排查手册补一条：装/换版本后如果 reload 一直转圈，是卸载被拖死，重启进程即可。

## v0.5.0

### 新增：自适应防抖（按用户调节合并窗口）

固定 2 秒对两类人都不合适：爱连发的人经常"第二轮还没发完就回了"，习惯一句一条的人
每次白等 2 秒。现在按 `(会话, 用户)` 学习发消息节奏：

- `ctm/adaptive.py`：记录最近 12 条消息的时间戳，只统计**间隔 ≤ 15s** 的相邻消息
  （更长的是"新一轮对话"，不算节奏），取中位数 × 1.35，夹在
  `aggregation_adaptive_min_seconds..max_seconds`（默认 0.8–6s）。
- 样本不足（<2 个间隔）→ 用基础值 `aggregation_debounce_seconds`（默认 2s，冷启动）；
- 有足够历史但从未连发 → 直接取下限，回得更快；
- 永不突破聚合总等待上限；`Aggregator` 每轮记录 `wait_seconds`，页面「聚合进行中」
  新增"本轮窗口"列，`/overview` 的 `aggregation.windows` 暴露学习结果。
- 字典上限 512 个 (会话, 用户)，超出淘汰最久没说话的，避免无限增长。
- 配置：`topic.aggregation_adaptive_enabled` / `_min_seconds` / `_max_seconds`。

### 修复：切分时没有真正保存细节（诊断报告 3.1–3.3）

报告结论：`mode=hint` 下从未切分，而 `summarizer` 从未注入，归档摘要只有
「话题标题 + 最后一句前 120 字」——切与不切都丢细节。本次三层一起修：

1. **归档喂饱**：`main.py` 构造 `Archiver` 时注入 `summarizer`
   （`_summarize_with_model`，走当前会话模型，超时/失败回退规则摘要）。
   新增 `_turn_buffer`（每会话 24 轮、4000 字）与 `job.topic_transcript`：
   摘要输入由"标题 + 最后一句"改为**切分点之前该话题的整段对话**。
   摘要要求四段结构（在解决什么 / 已确认的结论与参数 / 未完成事项 / 踩过的坑），
   200–400 字，优先保留文件名、配置项、命令、数字、报错关键词。
2. **硬切也归档**：`SOFT_BOUNDARY`、`HARD_SWITCH`、`mode=auto` 新建对话、
   `/ctm topic new` 都会把旧话题交给归档器（此前硬切把 `old_topic_id` 置空，
   `auto` 反而成了细节丢失最严重的一条路）。
3. **摘要可召回**：`memories(kind=summary)` 的 `importance` 由 0.6 提到 0.8；
   `memory.assertion_confidence_threshold` 0.70 → 0.55，参数/结论类断言更容易入库。

### 调整：判定阈值（诊断报告 4.2）

- `topic.judge_min_message_length` 6 → **2**：3 字以上的中文短句不再一律按延续，
  会进入相似度判断或交模型（受 `judge_max_checks_per_hour` 限流）。
- `topic.min_turns_before_switch` 3 → **4**：避免"每句话都换一段"。
- 其余建议（`mode=hint`、`strategy=soft`、`preserve_recent_topics=2`）本就是默认值，未改。

### 测试

- 新增 `tests/test_adaptive.py`（14 项）：关闭回退、冷启动、连发/单发、上下限夹取、
  horizon 过滤、统计、聚合器接线。
- 新增 `tests/test_archiver_summary.py`（7 项）：整段对话进 prompt、四段式回退、
  模型失败回退、`summary` 记忆 importance ≥ 0.8、新默认值与 schema 一致。
- `tests/test_entry_and_fallback.py` 增加：summarizer 必须被注入、轨迹缓冲、
  `/ctm topic new` 标记旧话题并清空轨迹。
- 全量 **88 tests OK**（无 AstrBot 环境时条件跳过）。


## v0.4.2

### 新增：自检（失效后**能看见**）

一次历史故障复盘得出：AstrBot 插件可以"加载成功、启动日志正常、配置生效"却一条消息
都不处理，且全程没有 ERROR。这类故障有四道静默门禁，v0.4.2 把它们收拢成一份清单：

1. 全局 `plugin_set` 白名单未包含本插件（框架在 `waking_check` 直接丢弃 handler）；
2. handler 被写成模块级函数（框架 partial 绑实例后 TypeError 被 `call_handler` 吞）；
3. 同优先级其他插件 `stop_event()` 抢占事件；
4. `basic.enabled=false` / `topic.mode=off` / 会话被 `/ctm topic off`。

- `ctm/selfcheck.py`：`run(plugin)` 产出 `{ok, summary, items[]}`，每项带
  `level = ok|info|warn|error`、人话说明与 `fix` 修复动作；单项异常不影响其余检查。
- **`/ctm doctor`**（别名 `/ctm selfcheck` / `/ctm check` / `/ctm 自检`）：
  文本体检，`[XX]` 就是"为什么不工作"，并直接给出下一步。
- **状态页自检卡片**：页面顶部红条 + 逐项清单，5 秒刷新；阻断项变红、警告变黄。
  `/astrbot_plugin_ctm/selfcheck` 与页面、命令共用同一份判定（不会出现"页面绿、
  实际死"的两套逻辑）。
- 补上两条"声明了但从未触发"的日志：`WARN_PROMPT_GROWTH_CAPPED`（注入被增幅上限
  裁剪，带裁剪前后字符数）与 `WARN_BUDGET_OVERFLOW`（预算装不下任何一条）；
  渲染后为空时记 `DEBUG_SKIP reason=empty_injection`，不再静默。
- 新增心跳：`diag.last_entry_at / last_decision_at`，判据是"入口 0 次 + 请求钩子
  有次数 = 派发被拦"，比单纯看"有没有日志"可靠。
- 顶部指标新增"入口消息""跳过/无决策"，直接看 `entries` 与 `skips`。

### 文档与资源

- 新增 `logo.png`（256×256，1:1）：深蓝紫底 + 三层话题卡 + 青色高亮条目，
  48px 缩小仍可辨认；AstrBot 会读取仓库根的 `logo.png` 作为插件图标。
- 新增 `docs/TROUBLESHOOTING.md`：按踩坑概率排序的 10 个坑，每坑给出
  「现象 / 原因 / 判定 / 解决 / 验证」；附日志码与 `DEBUG_SKIP reason` 速查表、
  一页速查表与反馈模板。
- README 增「常见坑（上架前必读）」速查表 + 兼容性表。

### 测试

- 新增 `tests/test_selfcheck.py`（14 项，纯标准库替身）：白名单缺失/空、派发被拦、
  handler unbound、DB 失败、聚合异常、会话关闭、坏插件不抛异常、文本渲染。
- 全量 **67 tests OK**（无 AstrBot 环境时 16 项条件跳过）。

## v0.4.1

### 修复（**重要：v0.4.0 在真机上完全静默、一条消息都不处理**）

- **根因**：5 个 `@filter.*` handler 写成了模块级函数（`async def ctm_on_event(event)`）。
  AstrBot 装载插件时会把插件实例 `functools.partial` 绑到 handler 的第一个位置参数上
  （`astrbot/core/star/star_manager.py`，4.26 / 4.28 / 4.29 一致），于是派发变成
  `ctm_on_event(实例, event)` → `TypeError: takes 1 positional argument but 2 were given`；
  该异常被 `pipeline/context_utils.py` 的 `call_handler` 吞掉，只留一行框架 ERROR
  （`Plugin Handler arguments do not match its definition.`），随后照常调用 LLM。
  外部表现：插件加载成功、启动日志正常、配置生效，但 `on_message` / `on_llm_request` /
  `on_llm_response` / 两个命令全部不执行 —— 库里 0 行、插件日志 0 行、回复无延迟。
- 5 个 handler 改为 `CtmPlugin` 的类方法（第一参数 `self`），行为不变。
- 新增启动自检 `ctm/bindings.py` + `CtmPlugin._verify_handler_binding()`：核对每个 handler
  是否已注册、是否绑定到本实例；异常时打 `WARN_HANDLER_BINDING` 并在日志里点明后果。

### 修复（真机现场实测发现的第二个门禁）

- 同一台设备上 `astrbot_plugin_ctm` **不在 AstrBot 全局 `plugin_set` 白名单**里
  （白名单是 `["*"]`=全部 或 显式列表）。不在名单内的插件，handler 会在
  `waking_check` 阶段被直接丢弃（只有 DEBUG 日志），表现与"插件没装"完全一样。
  CTM 是 11-13 新装的，而白名单还停在装 topic_router_pro 那天的旧列表。
- 新增启动自检 `_verify_plugin_set()`：不在白名单时打 `WARN_PLUGIN_SET`，
  并在日志里直接给出修复路径（WebUI → 配置 → 插件 → 加入 plugin_set）。
  `/ctm health` 也会打印 `plugin_set: ok|not_listed|empty|unknown`。

> 两个根因是**串联**的：先过 `plugin_set` 白名单，再过 handler 绑定。只修一个
> 仍然不会工作——真机上先补白名单、再升级到 v0.4.1 后，`entries/decisions/
> sessions/topics/turn_logs` 才从 0 变成 1。排查顺序建议：白名单 → 绑定自检 →
> `INFO_ENTRY` / `DEBUG_SKIP`。

### 新增（让"静默失效"这一类故障以后一定留痕）

- 入口 `INFO_ENTRY`：每条消息记 `session_id / text_len / mode / enabled / aggregate`。
- 4 个静默 return 点各记一条 `DEBUG_SKIP`，带稳定 `reason`
  （`disabled` / `mode_off` / `session_off` / `command` / `empty_text` /
  `aggregating_follower` / `empty_after_aggregate` / `inject_off`）。
- `on_llm_request` 记 `DEBUG_LLM_REQUEST`；`WARN_NO_DECISION` 不再受
  `diag.decisions == 0` 门禁限制（计数为 0 恰恰最需要留痕），并带上原因码。
- `Diag` 新增 `entries / llm_requests / skips / aggregation_anomalies`；
  `/ctm status`、`/ctm health` 展示入口计数与 handler 绑定自检结果。
- `/ctm health` 在"只有请求钩子被调用、消息入口从未进入"时给出明确提示
  （多半是同优先级插件 `stop_event()` 抢占，或本插件被会话级禁用）。

### 修复（兜底死锁）

- `_fallback_decision` 不再要求话题栈非空：空栈时用**不落库**的临时焦点
  （`_ephemeral_state`）照常判定并注入，避免"入口被抢占 → 栈永远为空 →
  兜底永远放弃 → 整类故障完全静默"的闭环。原因记为 `empty_stack_recovered`。

### 加固

- `Aggregator` 的 owner 等待加超时兜底（`max_wait + 5s`）：定时器异常时不再永久挂住
  用户消息；轮次溢出与超时通过 `on_anomaly` 回调记 WARN。
- `configure()` 提前到 `__init__`：即使 `initialize()` 因配置未启用提前返回，
  入口日志也一定能打出来。
- `basic.enabled=false` 由 INFO 改为 WARN，明确提示"插件不工作"。

### 测试

- 新增 `tests/test_bindings.py`（纯标准库）：把"模块级单参 handler 会被误绑"固化成回归用例。
- 新增 `tests/test_entry_and_fallback.py`：入口/跳过日志、空栈兜底、NO_DECISION 留痕。
- `tests/test_import.py` 增加断言：5 个 handler 必须是 `(self, event)` 类方法，
  且模块顶层不允许再出现同名函数。
- 全量 `48 tests ... OK`（无 AstrBot 环境时 11 项条件跳过）。

## v0.4.0

### 新增

- 四种运行模式 `off / mark / hint / auto`（`ctm/modes.py`）：mark 只记录不注入；
  auto 在置信度 ≥ `auto_threshold` 时调用 `conversation_manager.new_conversation`
  自动新建对话（等价 `/new`），可选 `new_conversation_notice` 提示。
- `debug_mode` 空跑：判定照常并记日志，但不注入、不切对话、不落话题状态。
- 指令族：`/ctm topic status|new [标题]|forget|off|on`；新增 `/topicweave`（别名"话题织机"）。
- 评测台 `tests/eval_topic_detection.py`：读 `platform_message_history`，
  输出混淆矩阵、P/R/F1 与模型调用占比（时间间隔代理真值）。
- 页面概览补充运行模式/自动切换阈值/调试状态。

## v0.3.1

### 新增

- 插件可视化页面 `pages/status/`：只读运行状态面板（核心指标、生效配置、聚合进行中、
  最近决策、最近话题、最近长期记忆、健康检查），每 5 秒自动刷新。
- 页面后端 `ctm/web_api.py`：`/astrbot_plugin_ctm/overview|turns|topics|memories|health`
  五个只读路由；老版本无 `astrbot.api.web` 时整体降级，不影响主流程。
- `Store.recent_turn_logs/recent_topics/stats`、`LongTermStore.recent_items/count_total`、
  `Aggregator.active_rounds` 等页面数据接口。

## v0.3.0

### 新增

- 内建消息聚合（`ctm/aggregation.py`）：按 `(会话, 发送者)` 分桶、防抖 2s、
  总等待上限 12s；连发消息合并成一轮，只触发一次判定与一次 LLM 调用。
- 双层话题判定（`ctm/topic_judge.py`）：启发式（相似度/承接词/换话题词/时间间隔/
  短消息保护）+ 可选 LLM 兜底（超时/报错/JSON 非法一律按延续）。
- 请求钩子兜底判定：消息入口被更高优先级者拦截时，仍在 `on_llm_request` 判定
  并注入提示，落 `WARN_PREEMPTED`。
- 配置：`topic.aggregation_*`、`topic.judge_*`、`topic.detect_in_hook_enabled`。

### 修复

- 软边界增加短消息保护，避免"嗯/继续"在低相似度时误切话题。

## v0.2.0

### 新增

- 长期记忆子系统 `ctm/longterm/`：跨会话抽取、召回、作用域隔离、容量淘汰、
  敏感信息过滤与审计（`lt_memories` / `lt_audit`）。
- `memory_search` / `memory_save` / `memory_forget` 三个 LLM 工具。
- `/ctm longterm list|delete`、`/ctm export`、`/ctm replay` 等管理命令。

### 实现

- 话题状态机：软边界压栈、回溯弹栈、显式硬切。
- 规则感知（情绪/粘性/指令/提问）、词法相似度。
- 短期记忆：话题摘要、用户断言、情节记忆的召回与打分。
- Token 预算装箱、单点注入、注入比例截断。
- 关系状态（亲密度/张力/未完成事项）与自然衰减。
- 异步归档：单 worker、指数退避重试、失败落 `archive_failures`。
- 配置解析（`config.py`）与 `_conf_schema.json` 双写一致性。

### 测试

- `tests/test_ctm.py`：11 项单测（配置、存储、话题、记忆、装箱、归档、长期记忆）。
- `tests/test_import.py`：AstrBot 接线导入 smoke。
