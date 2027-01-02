# CTM 人格状态增强系统（v1.1 落地记录）

> 基线 `v0.9.0-preview.31`；当前分支 `private/preview.48`（v0.9.2-preview.48，本地）。实现日期 2026-12-26；补齐于 2026-12-28。

## 与设计文档的基线差异（已按真实仓库修正）

- preview.34 起注入实现已迁到 `ctm/core/injection.py`；`ctm/injection.py` 保留兼容门面。人格注入仍在 `main._inject_persona`（走 `_attach_temp_part`，不改 `system_prompt`）。
- `006_persona.sql` 与已有 `006_character_history.sql` 冲突：真实迁移是 `007_persona.sql`，`SCHEMA_VERSION` 6 → 7。
- 现有 `ctm/character.py` 是纯函数 + `main` 侧 store 读写，没有 `character` 类接口；本次 S/M 状态在 `PersonaState.S/M` 中作为快照字段保留，渲染读取现有 character/relationship，没有重写 `advance()`/`apply_turn()` 数学。
- 现有项目没有 `WriteEvent.extraction_hint`：新增 `ctm/shared/pragmatics.py`，memory.write 与 persona.extract 共用同一套 roleplay/irony 判断（`dialogue_flags`）。

## 已实现

- `ctm/persona/state.py`：白名单 `TRAIT_SPACE`、锚点、初始状态、schema 校验。
- `ctm/persona/extract.py`：规则层信号（语气/简洁/直接/幽默/正式/主动/耐心/纠偏），roleplay/反讽/诱导/引用过滤。
- `ctm/persona/evolve.py`：L 候选池、独立来源/跨会话/正反比/时间跨度四条件、纠偏权重、锚点漂移、速率与冷却、observe_only。
- `ctm/persona/render.py`：对话状态增量 + proactive 场景片段；只给倾向，末尾固定“保持与系统人格设定一致”。
- `ctm/persona/store.py` / `log.py`：`plugin_meta` 存状态，`persona_changes` 表存变更；`/ctm persona log/revert/diff/anchor/status`。
- `ctm/core/persona_caller.py`：core 唯一入口；`native_persona_available/id` 只读短哈希，不读取/记录原生人格全文。
- `main`：`persona.enabled=true` 时在 character 之后注入；`TurnDecision.persona_consumed_tokens` / `persona_diag`；`/ctm why` 人格段。
- proactive：`_compose` 可调用 `render_scene` 片段并交给润色；发送/宿主接管成功后写 `last_proactive_sent:{session}`；`on_message` 首条回复识别 `proactive_followup`；归档 `relation_nudge` 跳过 followup。
- 配置：`persona.*` 全套默认值（默认 `enabled=false`），schema 新增 persona 分组；`_conf_schema.json` 快照同步。
- 新增迁移 `007_persona.sql`；旧库自动升级。

## 仍未完成（下一阶段）

- **异步 LLM 人格抽取已接入（preview.34）**：规则层每轮；`PersonaCaller` 在强反馈或每 `async_interval_turns` 轮后台调用便宜模型，JSON 白名单校验后经 `observe_signals` 合并；失败回退规则层，不阻塞回复。未接单独 provider 配置，沿用当前会话模型。
- **M/S 来源分流与独立衰减已接入（preview.34）**：`evolve.advance_context` 在 user_turn 同步关系快照并让 S 向 character 当前值按 `S_half_life_turns` 逼近；proactive_followup 保持 M 不变、S 用 `proactive_followup_S_weight` 与 2 轮半衰期；system 不改状态。关系/character 本体仍由既有 archiver/character.apply_turn 维护，不重写其数学。
- **proactive 场景片段无润色时已改为 tone 模板变体**（preview.33）：`scene_style` 给出 warm/concise 标签，`compose_message(intent, tone)` 选温和/简洁模板；仍不是 LLM 生成，只是简单变体。
- `/ctm why` 的 persona 段基于 `persona_diag`，尚未覆盖所有历史 decision 行；`scheduled_turn` 目前只标 followup。
- 未加 per-turn 记录原生 persona 全文；按设计只读短哈希。

## 验证

- 全量 `441 tests OK`（本地 AstrBot 4.26.5 运行时）。
- 本地手工验证（未写入仓库）：单次强信号不提交 L；多来源+时间跨度后才提交；roleplay/诱导不进 L；`persona.enabled=false` 全部现有测试不变。
