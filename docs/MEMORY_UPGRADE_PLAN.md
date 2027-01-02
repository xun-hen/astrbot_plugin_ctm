# CTM 记忆系统升级计划

> 状态：**已实施（v0.9.2-preview.48，2027-01-02）**  
> 记录日期：2027-01-01  
> 参考对象：LivingMemory `2.18.1`（`master`，`bc3d7f0`，2026-12-21）  
> 参考项目：[lxfight-s-Astrbot-Plugins/astrbot_plugin_livingmemory](https://github.com/lxfight-s-Astrbot-Plugins/astrbot_plugin_livingmemory)

## 1. 定位

**只学习设计，不把 LivingMemory 当作 CTM 的依赖或后端。**

- CTM 继续使用自己的 SQLite 记忆体系、短/长期两路记忆和共享会话映射。
- 参考重点是：记忆生命周期、召回质量、写入一致性、证据链、管理面板。
- LivingMemory 的代码采用 AGPL-3.0；不要直接复制代码，只参考架构和交互思路。
- 本文件是计划，不代表功能已实现。

## 2. 研究依据

优先阅读的参考文档和模块：

| 主题 | LivingMemory 参考位置 |
| --- | --- |
| 总体架构/一致性/并发 | `docs/architecture.md`、`core/event_handler_modules/memory_reflection*.py`、`storage/conversation_store*.py` |
| 功能与召回因素 | `docs/features.md`、`core/managers/memory_engine*.py` |
| 作用域/隔离 | `core/memory_scope.py`、`core/memory_source.py`、`docs/features.md`「谁可以访问哪些记忆」 |
| 生命周期 | `core/managers/atom_lifecycle_manager.py`、`core/managers/consolidation_manager.py`、`storage/schema.py` |
| 备份与迁移 | `core/managers/backup_manager.py`、`storage/db_migration.py`、`core/plugin_initializer*.py` |
| 管理页/召回追踪 | `core/page_api_modules/trace_handler.py`、`recall_handler.py`、`docs/webui.md` |
| 插件服务（仅作边界参考） | `docs/plugin-service.md`、`contract/memory-recall/`、`core/plugin_recall.py` |

## 3. CTM 当前基础（已核对）

CTM 不是从零开始，升级应在现有模型上渐进：

- **短期记忆**：`summary / assertion / episode`，已有 relevance、salience、recency、usage 权重和话题相似度。
- **长期记忆**：`lt_memories`，已有 `profile / preference / event / task / fact` 类型，
  `active / candidate / stale` 状态，`dedupe_hash`、部分 `expires_at`、`confidence/importance`、
  `use_count/last_used_at`。
- **长期召回**：词面 token overlap + 时间衰减 + use_count 排序；
  已有近重复压制、重复注入惩罚和“探索位”。
- **写入**：归档队列、重试、失败记录、总结游标；长期记忆有相似合并。
- **共享**：`memory.shared_session_ids/alias` 与启动迁移已实现。
- **页面**：已有记忆列表、角色/健康/主动意图等状态页面。

尚未形成完整闭环的部分：`superseded / archived / dormant` 生命周期、类型化 TTL、
显式使用强化、可解释召回追踪、召回测试、来源证据链、迁移前强制备份与回滚守卫。

## 4. 借鉴清单

| 优先级 | 学什么 | 在 CTM 里怎么做 | 验收 |
| --- | --- | --- | --- |
| P0 | 记忆生命周期 | 在 `lt_memories` 上补 `superseded/archived/dormant`、按类型 TTL、旧事实替代、访问强化和归档恢复；不重做数据库 | 过期/被替代记忆不再注入；归档可恢复；老数据无损迁移 |
| P0 | 召回质量 | 现有 overlap/recency 上增加 IDF/BM25 风格权重（可选 FTS5）、近期补位、MMR 多样性、查询扩展和缓存失效；保留降级路径 | 召回更相关且不重复；无 FTS/无模型时仍工作；可解释分数 |
| P1 | 写入一致性 | 学修订号/总结游标校验/回滚守卫；归档前记录会话修订号，提交前校验，旧任务失效不写库 | 回滚/清空会话后无幽灵记忆；重载幂等 |
| P1 | 证据链 | 高价值记忆保留来源消息引用（原文不参与检索/Embedding）；支持重新总结、核验、深读 | 能从记忆查到来源；原文不污染检索 |
| P1 | 整理与归档 | 同主题/高相似度合并；低价值记忆归档；相反陈述不靠相似度直接删除 | 合并保留关键信息；归档出索引可恢复 |
| P2 | 管理面板 | 召回测试、召回追踪（候选/入选/丢弃原因）、记忆详情（TTL/状态/最后使用/来源）、编辑/合并/归档/恢复 | 面板能解释“为什么召回/没召回” |
| P2 | 边界与权限 | 参考白名单、身份别名、作用域联合召回；与现有 `shared_session_ids` 统一映射，不混用两套模型 | 不跨会话泄漏；共享 alias 行为不变 |
| 后置 | 向量/重排/图谱 | 只做可选实验，不作为默认依赖；先证明字面召回不足再上 | 关闭时与旧版一致；有独立超时/降级 |

### 明确不照搬

- 不引入 FAISS、Embedding Provider 作为启动必需项。
- 不把 CTM 改成 LivingMemory 后端消费方。
- 不先做 3D 图谱、实体图谱、复杂索引重建。
- 不复制 AGPL 代码；只参考设计文档和行为。

## 5. 分阶段实施

### Phase 0：基线与契约（0.5 天）

- 用现有 CTM 数据建一组本地验证样例：稳定事实、过期计划、相反偏好、
  同义重复、跨会话共享、回滚会话。
- 记录当前召回命中、注入长度、重复率，作为升级前基线。
- 不改 schema；只确定字段/兼容范围。

**产物**：基线观察记录（可放临时报告，不增加合成测试文件）。

### Phase 1：记忆生命周期（1.5–2 天）

- `ctm/longterm/store.py`：兼容迁移新增状态/字段；保留旧行。
- `ctm/longterm/manager.py`：
  - 类型 TTL：`event/task` 短，`preference/fact` 较长，`profile` 长期；
  - `superseded` 替代旧事实，`archived` 从召回移出但可恢复；
  - 只有显式检索/工具调用强化 `use_count`；自动注入不算；
  - 过期/替代/归档前检查幂等与审计。
- 短期记忆的 salience/usage 与长期生命周期保持独立，不混淆。

**验收**：
- 旧数据升级后仍可召回；
- 过期、被替代、归档记录不进入注入；
- 人工恢复后能重新召回；
- 归档/迁移失败不删除旧数据。

### Phase 2：轻量召回升级（1.5–2 天）

- `ctm/longterm/retriever.py`：
  - 在现有 overlap 上加入 IDF/BM25 风格权重或可选 FTS5；
  - 近期补位、MMR 多样性、候选不足策略；
  - 保留现有近重复压制/重复惩罚，避免退回“越聊越重复”。
- `ctm/memory_store.py`：短期召回与长期召回共享可解释的分数结构；缓存写入/删除失效。
- 查询扩展：允许使用最近有限轮对话，避免跨话题误召回。
- 检索追踪结构：query、候选、入选、丢弃原因、score 分量。

**验收**：
- 固定样例上比基线相关度更高、重复更少；
- 无新特性开关时行为不变；
- 任一路径超时/失败可降级；
- 每次注入能解释来源。

### Phase 3：写入一致性与安全（1–1.5 天）

- 归档任务保存会话修订号/消息索引；提交长期记忆游标前再次校验。
- 会话回滚、清空、`/new` 或重载后，旧任务不能写入新记忆。
- 长期记忆/配置迁移前生成备份；失败恢复旧库；归档写入幂等。
- 补充失败重试与关闭期间任务取消边界。

**验收**：
- 回滚测试不留下长期记忆；
- 重复提交同一批消息不重复入库；
- 迁移中途失败可恢复并可再次启动。

### Phase 4：证据链、面板与交互（1.5–2 天）

- 记忆详情页：类型、状态、TTL/过期、重要度、confidence、use_count、
  last_used、来源会话、来源消息引用。
- 召回测试/追踪页：按 query 查看候选和最终注入，显示被丢弃原因。
- 记忆操作：手动编辑、合并、标记过期、归档、恢复。
- 来源证据：原文单独存/引用，不进入检索索引与 Embedding。
- 复用现有「同行小屋」页面风格，不另起一套管理站。

**验收**：
- 用户能定位“为什么这条没被用上”；
- 编辑/归档/恢复后下一轮召回立即生效；
- 原文证据默认仅管理员可见。

### Phase 5：回归、真机与文档（1 天）

- 现有全量测试（当前 441 tests）+ 新增验证；
- 真机部署/重载、共享会话、就寝决策、主动行为回归；
- 更新 README/CHANGELOG/PERSONA 相关说明；
- 确认 SQLite 兼容、降级、性能与日志没有回退。

## 6. 总估算

- **核心三项（Phase 1–3）**：约 4–5 个等效工作日。
- **全部推荐范围（Phase 0–5）**：约 7–9 个等效工作日。
- 向量检索/图记忆如另案实施：额外 5–10 天以上；不纳入本轮承诺。

每个阶段应独立可验收、可部署，不等待全部完成再发布。

## 7. 开始实施前的确认项

1. 是否接受“CTM 保持自己的 SQLite 记忆体系，不接入 LivingMemory 作为依赖”？
2. 优先顺序是否按：生命周期 → 轻量召回 → 写入一致性 → 面板/证据？
3. 是否允许新增数据库字段/迁移（旧数据保留、失败可恢复）？
4. 是否暂缓向量检索/图谱与插件服务？

以上问题的默认答案均为“是”；如无异议，后续从 Phase 0/1 开始。

## 8. 实施记录（2027-01-02，v0.9.2-preview.48）

### 已落地

- **Phase 0/1 生命周期**：`lt_memories` 新增 `superseded_by/superseded_at/archived_at/
  dormant_until/ttl_kind`；`dormant`（TTL 到期）/`archived`（手动或整理归档）/
  `superseded`（同槽新值替代旧值）/`stale`；`restore` 清空 TTL；`_prune_scope`
  从删除改为归档；旧库迁移前用 SQLite backup API 备份（`backups/ctm-lt-*-before-migration.db`）。
  TTL 默认：event 7d / task 14d / preference 180d / fact 365d / profile 永久；
  旧行不强制加 TTL，保证升级后可召回。
- **Phase 2 召回**：`Retriever` 增加 IDF/BM25 风格词面权重（`recall.bm25_enabled`）、
  MMR 重排（`recall.mmr_lambda`）；`MemoryCaller` 当前话题标题进入查询扩展；
  `last_recall` 增加 query/strategy/scopes；短期召回增加内容缓存，写入/标记召回后失效。
- **Phase 3 一致性**：`Store.session_revision()` / `bump_session_revision()` /
  `bump_session_revisions_prefix()`；新话题、`/ctm switch hard`、`/ctm purge` 递增；
  `LongTermMemory` 抽取前后校验修订号；长期迁移前备份。
- **Phase 4 证据/面板**：`lt_evidence` 表（user/assistant 摘要，不参与检索）；
  `GET /memory/detail`、`/memory/trace`、`/memory/recall-test`；
  `POST /longterm/archive`、`/restore`、`/edit`；登录页长期记忆 tab 增加状态统计、
  召回追踪、召回测试、详情/证据、归档/恢复操作。
- **强化规则**：自动注入不再 touch；只有显式 search/工具调用 touch `use_count`。

### 验证

- 全量 `441 tests OK`；
- 本地临时脚本验证：TTL 到期转 dormant 不召回；恢复后可召回；同槽新值旧行
  `superseded` 且新值 active；证据写入；自动注入不增加 `use_count`、显式 search +1；
  会话修订号变化使旧任务失效；BM25 分数可解释；
- 真机部署后以数据库/健康接口再次确认 schema 兼容与共享记忆回归。

### 明确保留的边界

- 仍使用 CTM 自己的 SQLite；不依赖 LivingMemory/FAISS/Embedding/图谱；
- 向量检索/图谱/插件服务不在本轮；
- 证据原文仅管理页可见，不进入检索与 Prompt。
