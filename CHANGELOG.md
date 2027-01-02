# CHANGELOG

CTM（AstrBot 话题织机）的变更记录。这里只写对用户可见或行为有影响的变化。

**发布通道**

- `main`：市场正式版 `v0.9.1`（稳定线）
- `preview`：`v0.9.2` 预览线，当前 `v0.9.2-preview.49`（已推送 GitHub preview，未发布市场）

> 下文“预览版”默认指 GitHub `preview` 分支，不等于市场正式版。

---

## v0.9.2-preview.49 · 随机回复 QQ 空间评论

- 新增独立随机循环 `_qzone_reply_loop`：首次约 7–22 分钟，之后 1–4 小时随机；
  静音时段顺延；`qzone:next_reply_at` 持久化，reload 不重置。
- 读取机器人自己的空间说说（`service.query_feeds(target_id=uin, with_detail=True)`），
  只回一级评论；跳过自己、楼中楼、空评论、无 tid、已有机器人回复及已回复记录。
- 当前模型按说说正文 + 评论者昵称 + 评论内容生成 10–60 字回复；失败回退安全模板；
  不把私聊/隐私提供进 Prompt。经 Qzone `service.reply_to_comment` 发布。
- 新增设置：`qzone_reply_enabled`（默认 true）、`qzone_reply_first_delay_minutes=15`、
  `qzone_reply_min_interval_hours=1`、`qzone_reply_max_interval_hours=4`。
- 概览增加 `qzone_reply_enabled` / `qzone_next_reply_at`；`/ctm qzone status` 显示开关；
  新增 `/ctm qzone reply` 手动测试一条。
- 全量 441 tests OK。

---

## v0.9.2-preview.48 · 记忆系统升级（docs/MEMORY_UPGRADE_PLAN.md 全部阶段）

- **生命周期**：`lt_memories` 增加 `superseded_by/superseded_at/archived_at/dormant_until/ttl_kind`；
  `dormant`（TTL 到期）/`archived`（手动或整理归档）/`superseded`（同槽新值替代旧值）/
  `stale`；手动恢复清空 TTL；旧库迁移前用 SQLite backup API 备份；旧行保留、旧数据可召回。
- **TTL**：event 7d / task 14d / preference 180d / fact 365d / profile 永久（支持配置）；
  版本/配置类事实仍按 7 天。整理/溢出改为归档，不再物理删除。
- **强化**：自动注入不再 `use_count+1`；只有显式 `search`/记忆工具调用才强化；`last_recall` 增加
  query/strategy/scopes 且保留 scores/dropped。
- **召回**：IDF/BM25 词面权重 + 长度归一化，可选关闭；MMR 多样性；当前话题标题查询扩展；
  保留近重复压制/探索位；旧 overlap 路径可降级。
- **写入一致性**：`Store` 会话修订号；`/new`、自动新话题、`/ctm switch hard`、`/ctm purge`
  递增；`LongTermMemory` 在调用模型前和提交候选前双重校验，旧任务不写新记忆；
  迁移前备份、失败不删旧库；重复提交同 hash 幂等。
- **证据链**：新增 `lt_evidence` 独立表（user/assistant 摘要，不参与检索）；创建/合并/替代/更新时记录；
  `LongTermMemory.detail()` + 管理页详情。
- **管理面板**：`GET /memory/detail`、`/memory/trace`、`/memory/recall-test`；
  `POST /longterm/archive`、`/restore`、`/edit`；「同行小屋」长期记忆页加入状态统计、
  生命周期 TTL、最近召回追踪、召回测试、详情/证据/归档/恢复。
- 数据库表数 18→19（新增 `lt_evidence`）；schema v7 不变；全量 441 tests OK；
  本地临时验证 TTL/superseded/归档恢复/自动不 touch/显式 touch/修订号失效/BM25/证据通过。

---

## v0.9.2-preview.47 · 白天休息也能恢复精力

- `character.advance` 新增白天休息恢复，不必只靠夜间睡眠：
  - 用户消息含“午休/午睡/小憩/眯一会/打个盹/休息一下/躺一会/补觉”等信号时开启
    `rest` window（默认 `rest_duration_minutes=45`）；`/ctm rest [minutes]` 可手动开启；
  - 完全空闲超过 `rest_idle_after_hours=2` 小时后，超出部分也按“空闲休息”恢复；
  - 休息时段按 `rest_recover_per_hour=0.12` 恢复精力，并且不再同时扣清醒衰减；
  - 夜间睡眠恢复优先，和休息窗口重叠时只算一次；`rest_idle_after_hours=0` 可关闭空闲休息。
- 休息窗口存 `state.extra._rest_start/_rest_until`，不改 schema；过期清理。
- 新增 `character.rest_recover_per_hour` / `rest_duration_minutes` / `rest_idle_after_hours` 设置和 schema。
- 全量 441 tests OK；临时验证空闲 3 小时（2h 阈值 + 1h 休息）精力 0.5→0.58，
  显式休息 1 小时 0.5→0.62。

---

## v0.9.2-preview.46 · QQ空间改为随机时间心血来潮发布

- 不再在每条主动聊天消息送达后同步发空间。
- 新增独立 QQ 空间随机说说循环（`_qzone_loop`）：
  - 首次延迟基准 `qzone_first_delay_minutes=20`，实际约 10–30 分钟；
  - 之后在 `qzone_min_interval_hours=4`–`qzone_max_interval_hours=12` 之间均匀随机；
  - 静音时段自动顺延；`qzone:next_post_at` 持久化在 `plugin_meta`，reload 不重置；
  - Qzone 插件晚加载时每 5 分钟探测；失败后约 5–30 分钟再试。
- 随机说说不依赖 proactive intent：借用最近真实会话的模型/人格生成，只给角色心情/精力/健康与随机日常主题，不传私聊内容；模型失败用安全模板。
- 概览 `proactive.qzone_next_at` 暴露下次计划；设置新增 `qzone_first_delay_minutes`、`qzone_min_interval_hours`、`qzone_max_interval_hours`。
- 手动 `/ctm qzone status|post <文本>` 保留。
- 全量 441 tests OK。

---

## v0.9.2-preview.45 · 主动发 QQ 空间（可选接入 astrbot_plugin_qzone）

- 检测已加载的 `astrbot_plugin_qzone`（Zhalstar）实例与公开 `qzone_api`；插件不存在/未激活时
  静默跳过，不影响原有聊天主动消息。
- 每次主动意图实际送达（`sent` 或宿主 `acked`）后，可选同步发布一条 QQ 空间说说：
  - 当前会话模型按「角色此刻 + 主题」生成 25–80 字日常内容；失败回退安全模板；
  - 不把私聊记录/具体用户/承诺/健康诊断交给模型，只给心情/精力/健康与通用主题；
  - 通过 `qzone_api.publish(text, images=[], client=...)` 发布，`client` 用 Qzone 插件的 `cfg.get_client()`。
- 新增 `proactive.qzone_enabled`（默认 true）；`ProactiveManager` 新增 `qzone_publisher` 回调，
  `last_scan` 增加 `qzone` 计数；概览 `proactive.qzone_available` 显示是否检测到插件。
- 新增 `/ctm qzone status|post <文本>`（管理员命令），用于检测插件和手动测试发布。
- 新增 `ctm/integrations/qzone.py`；schema/配置快照更新；全量 441 tests OK。

---

## v0.9.2-preview.44 · 人格模式提示词可在设置中编辑

- 说明：`daily / comfort / playful / serious` 是 CTM 按意图自动选择的四种回应模式，
  不是 AstrBot 人格列表；之前只有 `intent.persona_router` 开关，没有可编辑的模式内容。
- 设置 → 意图新增「人格模式提示词（daily / comfort / playful / serious）」对象分组，
  可分别编辑四种模式的软约束；默认值与内置文案一致。
- `IntentConfig.persona_mode_prompts` + `InjectionBuilder` 读取设置；留空回退默认。
- schema 快照/配置快照更新；全量 441 tests OK。

---

## v0.9.2-preview.43 · 主动消息激活修复

- 新增 `silence` 主动来源：会话沉默超过 `min_silence_hours`（默认改为 4 小时）后生成轻问候；
  每个会话仍受每日去重、24h 最小间隔、静音时段、精力和每日上限约束。
- `sources` 默认改为 `promise / tension / follow_up / silence`；`follow_up` 的共享记忆任务
  会解析回真实平台会话，不再尝试发往 `shared:<alias>` 伪会话。
- `tension_threshold` 与 `confidence_threshold` 默认降到 `0.35`，让真实关系张力能过闸门。
- 过老的 pending promise（超过 14 天，带 created_at 的记录）不再作为主动候选。
- 启动/重载后约 15 秒先扫描一次；每轮候选/创建/发送/跳过原因记入 `last_scan`（overview API），
  有候选但未发送时写 INFO 日志，解决“几乎没激活过且看不到原因”。
- 长期记忆 `source_session` 保留真实会话（scope 仍走共享映射）；旧数据迁移也保留源会话。
- 全量 441 tests OK。

---

## v0.9.2-preview.42 · 共享记忆：设置页配置 + 旧数据迁移

**推荐配置方式**

- 在 AstrBot 插件设置 → 记忆 →「共享记忆的会话列表」直接添加 `session_id`（可添加多条，无需改配置文件）
- 「共享记忆组别名」默认 `me`；设置后这些会话共用一份记忆
- 高级项 `memory.shared_sessions` 仍支持 `alias → [session_id...]` 多组 JSON
- `/ctm sessions` 可列出最近会话 ID，方便复制到设置页

**共享范围**

- 长期记忆：映射到同一个 scope `user:shared:<alias>`
- 短期记忆：摘要 / 断言 / 情节写入 `shared:<alias>`，互相可召回
- 长期抽取、召回、`memory_search/save/forget`、`/ctm longterm`、`/ctm forget`、
  就寝决策的长期记忆检索都走同一映射
- 话题栈、角色状态、关系、主动 followup 标记仍按原会话隔离

**旧数据迁移（启动时自动执行）**

- 短期记忆从旧成员 session 复制到 `shared:<alias>`，按 type + content + 发话轮次去重
- 长期记忆从旧 `user:<platform>:<sender>`（群会话为 `group:`）复制到 `user:shared:<alias>`，
  按目标 scope 的 `dedupe_hash` 去重
- 旧行保留不删除；重复启动不会重复写入；迁移失败只告警，不阻塞启动
- 设置项列表与高级 JSON 分组会合并

**验证**：全量 `441 tests OK`；本地临时验证迁移与幂等通过。

---

## v0.9.2 预览线（按版本）

| 版本 | 主要变化 |
| --- | --- |
| preview.41 | 多会话共享记忆底座：`memory.shared_sessions`、`shared:<alias>` 短期记忆/`user:shared:<alias>` 长期 scope，各记忆入口统一映射 |
| preview.40 | 「同行空间」状态页新增角色状态面板；「同行小屋」新增健康条与情绪/健康标签；静态资源缓存版本参数 |
| preview.39 | 修正健康归属：角色健康只由角色自己的睡眠/精力/事件演进；用户症状不再改角色健康；`persona.enabled` 默认开启 |
| preview.38 | 单滑块情绪（难过→低落→平静→轻松→开心→兴奋，每轮 ±0.08）；独立健康 `health` 与五档健康状态 |
| preview.37 | 就寝决策读取最多 8 条相关长期记忆；模型可设 `exception` 走出 21:00–03:00 范围，须有 reason 依据；新增 `sleep_exception_enabled` |
| preview.36 | 就寝规则补齐农历除夕（2024–2040 春节日期表，按 `YYYY-MM-DD` 匹配）；除夕/跨年回退 00:30 |
| preview.35 | 新增 `ctm/persona/sleep.py`：20:00 后由模型/人格/日期决定今晚 bedtime，按夜缓存，失败回退规则；`/ctm sleep [status|decide]` |
| preview.34 | 人格异步 LLM 抽取；M/S 来源分流与独立衰减；injection 迁移到 `ctm/core/injection.py`（旧路径兼容） |
| preview.33 | proactive 场景渲染：无润色模型也生效 |
| preview.32 | 人格状态增强系统第一版（L/M/S 状态、锚点、日志与回滚） |
| preview.31 | 记忆模块化（短期/长期两路记忆重新接线） |
| preview.29 | 长期记忆：事件记忆 candidate → active 转正，不再沉底 |
| preview.26–28 | 阶段 0–3 重构：插件门面解耦、长期记忆拆分、事件流水线、启动/存储阻塞治理、登录页小步优化 |
| preview.25 | 重写插件介绍 |
| preview.24 | P3 人格路由 + 关系联动；P4 合并调用 A/B + Typing |
| preview.23 | P2 意图模型层 + 融合 + 变异器 |
| preview.22 | 聊天化标点 |
| preview.21 | 分段发送，不再一次发一大段 |
| preview.20 | 少说一点、像人一点 |
| preview.19 | P0/P1 意图规则层 + 软约束注入 |
| preview.18 | 输入净化（P1-1/P1-2）；EVL 分句（P0/P1 先行） |
| preview.17 | M5 扩展注册机制；M6 平台兼容性声明 |
| preview.16 | 清理插件描述带来的日志噪音 |
| preview.15 | 重做 AstrBot 插件配置设置界面 |
| preview.14 | 作息不固定：大致时段 + 浮动缓冲 |
| preview.13 | P1 收尾：零依赖图表 + 交互细节 |
| preview.12 | 后台 UI/UX 评审落地（P0 + 部分 P1） |
| preview.11 | 后台表格可读性 |
| preview.10 | 首页插件介绍 + 后台更丰富、更温馨 |
| preview.9 | 登录后的「同行小屋」后台（页内实现） |
| preview.8 | 修复面板内登录页无法读取账户状态 |
| preview.7 | 登录页：服务端账户可用 |
| preview.6 | 登录页：首次进入引导创建本地账户 |
| preview.5 | 新增登录页（插件页面） |
| preview.4 | M4 策略可视化；问题报告修复 |
| preview.3 | M3 表达编排钩子；默认策略调整 |
| preview.2 | M2 主动行为钩子（默认关闭） |
| preview.1 | M1 角色状态层（默认关闭） |

---

## v0.9.0 及更早正式版 / 预览版

| 版本 | 摘要 |
| --- | --- |
| v0.9.1 | 市场正式版（`main`）；稳定线，不含 v0.9.2 预览功能 |
| v0.8.7-preview.1 | 仅同步版本号与文档，代码与 v0.8.6 相同 |
| v0.8.6-preview.1–6 | 多图聚合修复、真实组件识别、可观测性/自检、市场审查修正（不再改写 `system_prompt`） |
| v0.8.5（正式版） | 把 v0.8.0-preview.3 转正：回溯整栈定位、8 层话题栈、长话题分块摘要、LRU、否定极性翻转等 |
| v0.8.0-preview.1–3 | 回溯接线、会话级缓存上限、长话题分块摘要、记忆适配器、状态页写操作、CI，及真机报告修复 |
| v0.7.0–v0.7.3 | 最近消息重叠判定、相似度合并、测试会话前缀清理、`/ctm why`、单一预算、标题/兜底修复、文档 |
| v0.6.0–v0.6.1 | 长期记忆自动抽取修复、词法相似度修复、stale 通道、召回词面项、情绪 0 不写 episode、日志清理 |
| v0.5.0–v0.5.2 | 自适应防抖、合并窗口调节、切分细节保留、热重载页面/自检修复、卸载卡死修复 |
| v0.4.0–v0.4.2 | 四种运行模式、指令族、评测台；修复静默失效与兜底死锁；新增自检 |
| v0.3.0–v0.3.1 | 内建消息聚合、双层话题判定（规则+可选 LLM）、请求钩子兜底判定 |
| v0.2.0 | 长期记忆子系统、三个 LLM 记忆工具、管理命令、话题状态机、规则感知、短期记忆召回 |

---

### 说明

- 数据库：当前预览线 schema v7（19 表）；v0.9.1 正式版为 schema v6（17 表）。
- 预览版升级前仍建议备份 `ctm.sqlite3`；迁移会自动执行。
- 测试数字仅对当时版本有效；最新版本以 `441 tests` 为准。
