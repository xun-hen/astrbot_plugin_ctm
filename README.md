# 与你的记忆相伴（Cognitive Turn Manager）

**会记住、接得住、像个人的 AstrBot 对话认知与表达层。**

和 AI 聊天，常见的遗憾是：它每次都像第一次见你，换个话题就把刚才的情绪弄丢，
回答工整得像说明书，安静下来以后也不会再想起你。CTM 在 AstrBot 原生人格和主模型之上
维护一层有边界的状态，只通过临时内容块注入，不修改 `system_prompt`。

> **版本**
> - 市场正式版：`v0.9.1`（`main` 分支）
> - 当前预览构建：`v0.9.2-preview.49`（人格状态层 L/M/S，`persona.enabled` 默认 `true`）
> - `preview.49` 已发布到 GitHub `preview` 分支，未发布市场。

## 它做什么

- **记得住**：跨会话长期记忆——偏好、约定、任务、画像，以及有意义的经历（`event`）。
  异步抽取、按需召回、按预算注入；支持年度/回顾类查询提高事件记忆权重。
- **接得上**：软话题边界只压栈、不清空；换话题不丢情感上下文，聊回旧话题自然接上。
- **有状态**：按 persona 维护精力/心情（`character`），时段与互动缓慢变化；作息按大致时间 + 浮动缓冲。
- **会主动**：从承诺、张力和长期任务里挑时机，只回原会话问一句；静默、每日上限、静音、精力门等闸门全通过才发。
- **听得懂**：规则 + 可选便宜模型判断请求/拒绝/不满/玩笑式反讽，再决定用 daily / comfort / playful / serious 哪种方式接。
- **像个人**：聊天化标点、低概率语气词、时间/数量模糊、受控不完美（默认关），并把长回复拆成 2–3 条短消息逐条发。

## 设计要点

- **一个决策点**：每轮只产出一个 `TurnDecision`；只在 `on_llm_request` 这一个请求钩子注入
  （记忆、角色、人格、意图分别作为临时内容块追加），归档在后台单 worker 执行。
- **注入红线**：不写 `req.system_prompt`，一律 `extra_user_content_parts` + `TextPart.mark_as_temp()`；
  不改 AstrBot 原生人格的 `system_prompt`，不在日志里记录原生人格全文。
- **预算与可观测**：预算装箱会记录保留/丢弃项；`memory_diag`、`persona_diag`、`/ctm why`、页面后台
  可回放判定、记忆消耗、降级原因与冲突标记。
- **可关闭、自托管**：模块各有开关；SQLite 数据在本地；账户无需邮箱；零第三方依赖。

## 能力

| 能力 | 说明 |
| --- | --- |
| 话题与聚合 | 连发消息合并；自适应防抖 **0.8–15.0s**（默认基础 5s），媒体轮 20s 安静期 / 60s 总上限；同一发送者只回一次 |
| 话题判定 | 启发式（相似度/承接词/换话题词/时间间隔）优先，拿不准时才问便宜模型；失败按延续 |
| 软话题边界 | 切话题只压栈不清空；回溯旧话题弹栈衔接；支持一次性判定纠正（10 分钟 TTL） |
| 整段摘要 | 切分话题时把完整对话压成四段式摘要写入 `topics.summary` 与 `memories(summary)` |
| 长期记忆 | 异步抽取（每 2 轮一次，可配），跨会话记住用户/群聊；偏好/画像/任务/事实/事件；按相关性、重要度、新近度和预算召回 |
| 记忆生命周期 | `active / candidate / dormant / archived / superseded / stale`；按 kind TTL（event 7d/task 14d/preference 180d/fact 365d/profile 永久）；同槽位新值使旧行 superseded；整理/溢出归档不删除；可恢复；旧库迁移前列备份 |
| 召回质量 | 词面 IDF/BM25 权重 + 原 overlap 混合、MMR 多样性、当前话题标题查询扩展；保留旧 overlap 降级（`recall.bm25_enabled` / `mmr_lambda`）；最近召回快照含 query/strategy/scores/dropped |
| 写入一致性 | 会话修订号（`/new`、手动新话题、`/ctm switch hard`、`/ctm purge` 递增）；长期抽取任务提交前双重校验，旧归档任务不写新记忆；长期库迁移前 SQLite backup；写入/归档幂等 |
| 记忆证据链 | `lt_evidence` 独立表保存来源 user/assistant 摘要（不参与检索/排序）；创建/合并/替代/更新时记录；管理页详情可查看（管理员） |
| 事件记忆 | 有意义的一次性经历可一次转正（`event_promote_threshold=0.55`）；回顾/年度总结类提问提高事件权重 |
| 短期记忆包 | 话题摘要 / 用户断言 / 情节记忆按 Token 预算装箱注入 |
| 作用域隔离 | `user = platform:sender`、`group = platform:group`；群聊可同时读两者 |
| 跨平台共享记忆 | 设置页「共享记忆的会话列表」直接添加 session_id（或高级项 `memory.shared_sessions` JSON 分组）；映射会话共用长期记忆 scope（`user:shared:<alias>`）与短期记忆包（摘要/断言/情节写入 `shared:<alias>`）；启动时幂等迁移旧会话的短期/长期记忆到共享 scope；话题栈/角色/关系仍按原会话隔离 |
| 关系状态 | 亲密度、张力、未完成事项；慢变量 + 自然衰减；意图关系信号微调 |
| 角色状态（M1） | 按 persona 维护精力/心情/健康；心情是唯一滑块（难过→低落→平静→轻松→开心→兴奋），每轮最多移动 ±0.08，不会同时叠加多种情绪；角色自己的健康独立（健康/略疲惫/不适/生病/虚弱），只看角色睡眠、精力透支与角色事件（不用用户消息症状关键词）；睡眠恢复，精力长期透支会确定性概率着凉生病；**白天休息也恢复精力**：午休/小憩/休息一下等消息开 rest window，空闲超 2h 后超出部分也按休息恢复（0.12/h）；`/ctm rest [minutes]` 可手动开启；时段派生；精力空闲衰减 2%/小时；24h 历史曲线 |
| 主动关怀（M2） | promise/tension/follow_up/silence 四类候选 → 主动问候；沉默默认 4h、每日上限、静音时段、精力门/最小间隔等硬闸门，只回原会话；启动/重载约 15 秒先扫一次，`last_scan` 记录候选/跳过原因 |
| 主动发 QQ 空间 | 可选接入 `astrbot_plugin_qzone`（Zhalstar）；不绑定主动聊天，按随机间隔（默认 4–12h，首次约 10–30 分钟）心血来潮发一条日常说说；用当前模型生成不泄露私聊的内容，经其 `qzone_api.publish` 发布；静音时段顺延、计划持久化 reload 不重置；插件缺失/失败自动跳过；`/ctm qzone status|post <文本>` 可检测/手动测试 |
| 随机回复空间评论 | 同样不定时：默认首次约 7–22 分钟，之后 1–4h 随机检查自己空间说说下的一级评论；跳过自己/楼中楼/已回复（含机器人已有回复），随机挑一条未回复评论，用当前模型生成 10–60 字回复并经 Qzone `service.reply_to_comment` 发布；`/ctm qzone reply` 可手动测试 |
| 意图推理 | 规则层 + 并行/合并便宜模型 + 融合；高置信规则不调模型；低置信不注入；≤150 字软约束 |
| 人格路由 | 意图驱动 comfort / playful / serious / daily（不是 AstrBot 人格，是 CTM 每轮自动选择的四种回应模式）；最小驻留 2 轮；支持影子模式；设置 → 意图 →「人格模式提示词」可自定义四种模式的软约束 |
| 表达编排（M3） | 人格模式 + 角色状态 → 表达意图（分段 / 软化 / 表情意图），经 `ctm_expression` 与回调暴露 |
| 表达变异 EVL | 聊天化标点、时间/数量模糊、低概率语气词、受控不完美（默认关）；2–3 条短消息、约 40 字/条、段间 600ms，可 `/ctm expression off` 关闭 |
| 人格状态层（`persona`，preview.49） | L/M/S 动态状态；L 只允许白名单特质并受锚点/速率约束；规则信号抽取 + 异步 LLM 抽取（按间隔/强反馈后台执行，失败回退规则）；M/S 来源分流与独立衰减；`persona.enabled` 默认开启 |
| 夜间就寝决策（preview.49） | 默认 20:00 后由人格/日期/模型决定今晚 bedtime；会带入相关长期记忆（考试、旅行、生日、约定等）与人格倾向；跨年夜/除夕规则回退 00:30；特殊日子模型可设 `exception=true` 走出 21:00–03:00 正常范围（需 reason 依据）；store 按夜缓存；失败回退规则/基础作息；`character` 时段与精力计算使用当夜 bedtime；`/ctm sleep [status|decide]` |
| 主动场景接线 | `persona` 开启时 proactive 发送前走 `render_scene` 并交给润色（无润色模型时回退模板）；`last_proactive_sent` 标记让首条回复识别为 `proactive_followup`，归档不入 `relation_nudge` |
| 策略可视化（M4） | `GET /strategies`、`GET /relation`、`GET /character`、`GET /character/history`；页面纯 SVG 图表（无第三方依赖） |
| 登录页 / 同行小屋 | `pages/login/`：暗色登录页 + 新手教程 + 本地账户（用户名+密码，无邮箱，服务端 session）；后台含概览/长期记忆/话题/决策/角色状态/主动关怀/策略/健康 |
| 运行状态页 | `pages/status/` 保留旧只读面板：核心指标、聚合、最近决策/话题/记忆、自检红条 |
| 拓展注册（M5） | 宿主可注册主动候选来源与表达微调器；异常隔离；见 [docs/EXTENDING.md](docs/EXTENDING.md) |
| 平台能力（M6） | 运行期探测文本/图片/文件/引用与媒体窗口；`GET /capabilities`；见 [docs/PLATFORMS.md](docs/PLATFORMS.md) |
| 可管理 / 自检 | `/ctm` 命令 + `memory_search / memory_save / memory_forget` 工具；`/ctm doctor` 检查白名单/绑定/入口/DB/聚合/版本/功能闭环等 |
| 可回退 | `basic.enabled=false` 完全停用；各子模块可单独关闭；`persona.enabled=false` 可完全退回基础角色状态 |

## 安装 / 升级

要求 AstrBot `>= 4.26`，Python 3.10+。将目录放入 `data/plugins/astrbot_plugin_ctm/`（或在面板安装同名插件），
重启 / 重载。首次加载会在 `data/plugin_data/astrbot_plugin_ctm/` 建 `ctm.sqlite3`（当前 schema v7，19 张表）。
AstrBot 4.29.x 的「从链接安装」会先解到临时目录再原地替换并备份，已有数据库与记忆保留。

- **正式版 `v0.9.1`**：面板 → 插件 → 从链接安装，粘贴完整链接
  `https://github.com/xun-hen/astrbot_plugin_ctm`（默认 `main` 分支）。
- **预览版 `v0.9.2-preview.49`**：面板 → 插件 → 从链接安装，粘贴完整链接
  `https://github.com/xun-hen/astrbot_plugin_ctm/tree/preview`。它是预览构建，不是市场正式版；
  已装正式版的用户不会收到市场自动升级提示，需手动安装预览版。
  不要用面板的 `POST /api/v1/plugins/{id}/update` 拉默认分支，否则会回到 `main`（正式版）。
- 链接必须粘全；半截会被面板拒绝。
- 升级前建议备份 `ctm.sqlite3`；迁移会自动执行，旧库升级到 v7 后保留原有账户/记忆。

## 关键配置（默认值）

设置页现有 **14 组**（13 组原有 + `persona`），高级项折叠。

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `basic.enabled` | `true` | 插件总开关 |
| `topic.mode` | `hint` | `off` 不判定 / `mark` 只记录 / `hint` 判定并注入 / `auto` 自动新建对话 |
| `topic.aggregation_enabled` | `true` | 连发消息合并 |
| `topic.aggregation_adaptive_min_seconds` / `adaptive_max_seconds` | `0.8` / `15.0` | 自适应防抖窗口下限/上限 |
| `topic.aggregation_debounce_seconds` | `5.0` | 基础/冷启动窗口 |
| `topic.aggregation_media_window_seconds` / `media_max_wait_seconds` | `20.0` / `60.0` | 含媒体轮次的安静期/总等待上限 |
| `topic.judge_enabled` | `true` | 话题判定；`judge_provider_id` 留空沿用当前模型 |
| `topic.judge_max_checks_per_hour` | `30` | 每会话每小时模型判定上限 |
| `topic.min_turns_before_switch` | `4` | 新话题最小驻留轮数 |
| `topic.auto_threshold` | `0.8` | `auto` 模式切换阈值 |
| `topic.auto_switch_strategy` | `soft` | `off`/`soft`（压栈，推荐）/`hard` |
| `topic.detect_in_hook_enabled` | `true` | 请求钩子兜底判定 |
| `memory.injection_budget_tokens` | `1000` | CTM 注入总预算（短期+长期共享） |
| `memory.shared_session_ids` | `[]` | 设置页可添加的共享会话 ID 列表（例如微信/QQ 的 unified_msg_origin）；`/ctm sessions` 可查看最近会话 ID |
| `memory.shared_session_alias` | `me` | 上述列表共享的组别名（短期 `shared:<alias>`，长期 `user:shared:<alias>`） |
| `memory.shared_sessions` | `{}`（字符串 JSON） | 高级项：多组 alias → session_id 列表；与上面的列表合并。留空不共享 |
| `injection.max_prompt_growth_ratio` | `0.25` | 注入不超过原 prompt 的 25% |
| `longterm.enabled` | `true` | 长期记忆总开关 |
| `longterm.extract.every_n_turns` / `max_calls_per_hour` | `2` / `30` | 抽取频率与上限 |
| `longterm.extract.event_promote_threshold` | `0.55` | 事件候选转正阈值（一次经历可转正） |
| `longterm.recall.max_tokens` / `timeout_ms` | `800` / `800` | 召回预算与硬超时 |
| `longterm.recall.allow_agentic` | `false` | 可选分页召回（预算 400 tokens、2 轮、游标） |
| `longterm.recall.bm25_enabled` / `mmr_lambda` | `true` / `0.1` | BM25/IDF 词面权重 / MMR 多样性（0 关闭） |
| `longterm.lifecycle.ttl_event_days` / `task` / `preference` / `fact` / `profile` | `7` / `14` / `180` / `365` / `0` | 按类型 TTL（天；0=永久）；到期转 dormant 不删除 |
| 管理页记忆 API | — | `GET /memory/detail`、`/memory/trace`、`/memory/recall-test`；`POST /longterm/archive`、`/restore`、`/edit`；证据仅管理页可见 |
| `character.enabled` | `true` | 角色状态层 |
| `character.energy_decay_per_hour` | `0.02` | 空闲精力衰减（2%/小时） |
| `character.rest_recover_per_hour` | `0.12` | 白天休息每小时恢复精力（参考游戏里休息/吊床恢复，不必等到夜间睡眠） |
| `character.rest_duration_minutes` | `45` | 消息触发“午休/小憩/休息一下”或 `/ctm rest` 的默认休息时长 |
| `character.rest_idle_after_hours` | `2.0` | 白天完全空闲超过该小时数后，超出部分按休息恢复；0 关闭空闲休息 |
| `character.sleep_start` / `sleep_end` / `sleep_fuzz_minutes` | `23:30` / `07:00` / `60` | 大致作息与浮动缓冲 |
| `proactive.enabled` | `true` | 主动行为 |
| `proactive.quiet_hours` / `quiet_fuzz_minutes` | `23:00-08:00` / `30` | 静音时段与缓冲 |
| `proactive.min_silence_hours` / `daily_cap` | `4` / `1` | 沉默阈值 / 每日上限 |
| `proactive.sources` | `["promise","tension","follow_up","silence"]` | promise=未完成承诺；tension=张力；follow_up=长期任务；silence=沉默后的轻问候（每会话每天最多一次） |
| `proactive.tension_threshold` / `confidence_threshold` | `0.35` / `0.35` | 张力候选门槛 / 置信度门槛 |
| `proactive.scan_interval_minutes` | `10` | 后台扫描间隔；启动/重载后约 15 秒先扫一次；概览的 `last_scan` 可看候选与跳过原因 |
| `proactive.qzone_enabled` | `true` | 检测到 `astrbot_plugin_qzone` 时，按随机时间主动发 QQ 空间说说（不再绑定主动聊天送达）；概览 `qzone_available` / `qzone_next_at` 可看检测与下次计划 |
| `proactive.qzone_min_interval_hours` / `qzone_max_interval_hours` | `4` / `12` | 两次随机说说的间隔范围（均匀随机）；计划存 `plugin_meta`，reload 不重置 |
| `proactive.qzone_first_delay_minutes` | `20` | 首次随机说说延迟基准，实际在 0.5–1.5 倍间随机（约 10–30 分钟） |
| `proactive.qzone_reply_enabled` | `true` | 随机回复空间一级评论；楼中楼跳过，已回复/机器人已回复跳过（去重） |
| `proactive.qzone_reply_first_delay_minutes` / `qzone_reply_min_interval_hours` / `qzone_reply_max_interval_hours` | `15` / `1` / `4` | 首次约 7–22 分钟；之后 1–4 小时随机；计划存 `qzone:next_reply_at`，静音顺延 |
| `expression.enabled` | `true` | 表达意图（M3） |
| `evl.enabled` | `true` | EVL 表达变异（含分段发送） |
| `evl.typing_enabled` / `typing_max_segments` / `typing_delay_ms` | `true` / `3` / `600` | 分段发送开关/最多段数/段间间隔 |
| `evl.fuzzer_enabled` / `filler_enabled` / `imperfection_enabled` | `true` / `true` / `false` | 模糊化/语气词/受控不完美 |
| `intent.enabled` | `true` | 意图推理（规则+并行/合并模型）；`model_mode=parallel` |
| `intent.model_mode` | `parallel` | `parallel` / `merged` / `off` |
| `intent.persona_router` / `min_residence_turns` | `true` / `2` | 人格路由与驻留 |
| `intent.persona_shadow` | `false` | 只记录建议不切换 |
| `intent.relation_nudge` | `true` | 意图关系微调 |
| `intent.persona_mode_prompts` | 四种内置文案 | daily / comfort / playful / serious 的软约束提示词；在插件设置 → 意图 →「人格模式提示词」中分别编辑 |
| `persona.enabled` | `true` | 人格状态层（preview.49 默认开启；关闭后仅保留基础角色状态） |
| `persona.sleep_decision_enabled` | `true` | 夜间就寝决策（需 persona.enabled=true） |
| `persona.sleep_model_enabled` | `true` | 就寝决策可访问模型（带入长期记忆与人格状态）；超时/失败回退规则 |
| `persona.sleep_exception_enabled` | `true` | 特定日子（长期记忆有依据）允许走出 21:00–03:00 范围 |
| `persona.sleep_plan_hour` | `20:00` | 何时开始决定今晚 bedtime |
| `persona.sleep_bedtime_min` / `sleep_bedtime_max` | `21:00` / `03:00` | 允许的 bedtime 范围 |
| `persona.inject_max_tokens` | `120` | 人格片段预算（L/M/S 合计） |
| `persona.proactive.scene_render_enabled` | `true` | 主动消息场景渲染 |
| `persona.proactive.followup_window_minutes` | `30` | proactive_followup 标记窗口 |

## 命令（仅管理员）

```
/ctm status                 当前会话话题栈、关系状态、预算、长期记忆统计
/ctm topic status|new|forget|off|on
/ctm topics                 最近话题及摘要
/ctm memory list [type]     短期记忆列表（summary/assertion/episode）
/ctm memory edit <id> <content>
/ctm memory delete <id>
/ctm memory pin <id>
/ctm longterm list
/ctm longterm delete <id前缀>
/ctm forget <id前缀>         撤销误写入的长期记忆
/ctm stale list|mark <id前缀>
/ctm character              角色状态（精力/心情/时段）
/ctm intents [n]            最近主动意图
/ctm expression off|on|status  本会话 EVL 分段开关
/ctm persona status|diff|log|revert|anchor show|reset confirm
/ctm sleep [status|decide]   今晚人格就寝时间（decide 强制重算）
/ctm why                    回放本会话上一轮判定原因（含记忆/人格诊断）
/ctm replay <turn_id>       回放某轮决策
/ctm export                 导出本会话 JSON 到插件数据目录
/ctm switch hard            显式硬切换（等价 /new）
/ctm purge <会话前缀>        按会话前缀清理测试数据（危险）
/ctm health                 DB / 队列 / 长期记忆健康
/ctm doctor                 自检：白名单/绑定/入口/DB/聚合/版本等
/ctm 自检                    doctor 的中文别名
/ctm reset-auth confirm     删除本地账户与会话（忘记密码时用，危险）
```

## 数据与隐私

- 数据默认在 `data/plugin_data/astrbot_plugin_ctm/ctm.sqlite3`（WAL；schema v7，19 表）；
- 长期记忆只存抽取后的陈述，不存全部原始对话（话题摘要除外）；
- 记忆可定位、删除、标 stale；写入/删除记 `lt_audit`；群聊与用户作用域分离；
- 原生人格文本不写入 CTM 日志；`/ctm why` 只记录 `native_persona_available` 与短哈希 id；
- 账户/会话保存在本地 SQLite，不依赖邮箱或第三方服务。

## 架构

```
main.py                 AstrBot 接线（hook / 生命周期 / 命令 / LLM 工具）
config.py               强类型配置（与 _conf_schema.json 的 14 组对齐）
pages/login/            登录页 + 新手教程 + 同行小屋后台
pages/status/           旧「同行空间」只读状态页
ctm/
  aggregation.py        连发消息防抖聚合
  adaptive.py           自适应防抖（0.8–15s）
  perception.py         感知与输入净化
  topic_judge.py        话题判定（启发式 + 模型兜底；支持合并 intent）
  topic_state.py        话题栈/软边界/回溯/硬切
  cognition.py          TurnDecision（预算、persona/turn_source 字段）
  injection.py          Token 装箱 + Prompt 模板
  archiver.py           异步归档（单 worker + 重试）
  store.py              唯一 SQLite 入口（schema v7）
  commands.py           /ctm 子命令
  observability.py      日志码与诊断
  bindings.py           handler 绑定自检
  web_api.py            页面 API（22+ 路由）
  memory_store.py       短期记忆候选召回与打分
  relationship.py / character.py / proactive.py / expression.py
  intent/               意图规则、模型、融合、人格路由
  evl/                  Fuzzer / Fragmenter / Filler / Imperfection / Typing
  memory/               记忆模块（recall / write / agentic / logs / shared types）
  core/memory_caller.py、core/persona_caller.py   core 唯一调用入口
  persona/              L/M/S 状态、抽取、演化、渲染、存储、日志（preview.49）
  longterm/             长期记忆（config/store/retriever/extractor/manager）
  capabilities.py / registry.py / strategies.py / auth.py / runtime.py 等
```

架构与不变式见 [docs/DESIGN.md](docs/DESIGN.md)，路线图见 [docs/ROADMAP.md](docs/ROADMAP.md)，
意图/EVL 计划见 [docs/INTENT_EVL_PLAN.md](docs/INTENT_EVL_PLAN.md)，人格状态层说明见 [docs/PERSONA.md](docs/PERSONA.md)。

## 开发与测试

```powershell
python -m compileall .
python -m json.tool _conf_schema.json > $null
# 推荐：带 AstrBot 运行时（当前 441 tests OK；不含本地的合成测试文件）
$env:PYTHONPATH="F:\deep seek\dsh-astrbot;C:/Users/Administrator/AppData/Local/AstrBot/backend/app"
python -m unittest discover -s tests -p "test_*.py"
```

纯标准库也可运行；需要 AstrBot 的接线测试在缺少框架时条件跳过。详见
[docs/TESTING.md](docs/TESTING.md) 与 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

## 拓展与平台

- 拓展注册（M5）：`from astrbot_plugin_ctm.ctm import registry`，可注册 `@registry.register_candidate_source`
  与 `@registry.register_expression_modifier`；同步、不得 I/O、异常隔离；详见 [docs/EXTENDING.md](docs/EXTENDING.md)。
- 平台兼容（M6）：运行期探测文本/图片/文件/引用与媒体窗口，`GET /capabilities` 查看最近结果；
  实测 aiocqhttp（QQ/NapCat）；完整矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)。

## 兼容性与排障

| 项 | 说明 |
| --- | --- |
| AstrBot | `>= 4.26`；本地 4.26.5 与真机 4.30.x 已验证 |
| Python | 3.10+（真机 3.12） |
| 第三方依赖 | 无（纯标准库 + AstrBot 原生能力） |
| 页面 | 需要支持 `astrbot.api.web`；不支持时页面后端降级，命令仍可用 |
| 同装冲突 | 不要与 `astrbot_plugin_msg_aggregator` / `astrbot_plugin_topic_router_pro` 同装（都抢 `priority=1000`） |
| 白名单 | 把 `astrbot_plugin_ctm` 加入全局 `plugin_set`，否则 handler 被静默丢弃 |
| 装完第一步 | 发 `/ctm doctor`，没有 `[XX]` 才算生效；页面顶部也会显示自检红条 |

常见坑：不在 `plugin_set`、与同优先级插件同装、会话级 `/ctm topic off`、`basic.enabled=false`、
`topic.mode=off`、数据库路径无写权限、AstrBot 版本过低。更多见
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

## 许可

AGPL-3.0-or-later，与 AstrBot 保持一致。
