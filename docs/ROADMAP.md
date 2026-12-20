# ROADMAP · 陪伴能力增强（v0.9.x）

> 状态：**M0–M6 已实现**（`v0.9.0-preview.17`，schema v6）。
> 依据：`astrbot_plugin_ctm 功能增强报告`（2026-12-03）+ 真机使用数据 + 现有架构评审。
> 当前基线：`v0.9.0-preview.4`（market `v0.8.6`，schema v4，单测见 `docs/TESTING.md`）。

---

## 1. 定位与不变项

CTM 是**对话认知层中间件**：在 `on_llm_request` 单点决定「话题边界 / 长期记忆 / 关系状态」注入什么，
默认零第三方依赖、平台无关。本路线图只做**延伸**，不做重构。

不变项（任何里程碑都不得破坏）：

1. **可选、可关闭**：每个新模块一个配置组，`enabled=false` 时行为与旧版逐字节一致。
   > 例外（用户决定，2026-12-09）：v0.9.0-preview.3 起 M1–M3 三组默认开启；关闭后仍与旧版一致。
2. **零第三方依赖**：只用标准库 + AstrBot 原生能力。
3. **记忆/关系数据不变**：新表只增不改，`SCHEMA_VERSION` 只递增。
4. **自检契约**：`/ctm doctor` 的 6 固定项不增不减；新模块只在启用时追加可选检查项。
5. **版本规则**：预览版必须带 `-preview.N`（低于将来的正式号、高于市场版）。

---

## 2. 已定决策（2026-12-03）

### D1 主动消息：默认关闭，开启后由 CTM 自己发，可被打断

| 选项 | 结论 |
| --- | --- |
| 只落库 + API/回调 | ❌ 大多数用户没有宿主编排插件，功能等于没做 |
| 直接发送（无闸门） | ❌ 打扰/风控不可控 |
| **默认关 + 自发送 + 回调接管** | ✅ 采用 |

- 发送只回**原会话**，绝不跨会话/群发；宿主插件若注册 `on_ctm_proactive_intent`，改由宿主发送。
- 硬闸门：静默 ≥ 8h、会话 48h 内有活动、每日 ≤ 1 条、同意图只发一次（持久化，reload 不重发）、
  静音时段、精力门、置信度门。
- 发送失败只记 WARN + 最多 1 次重试，不轰炸。

### D2 角色状态作用域：按 `persona_key`

- 主键 `persona_key = persona_id or 'default'`，一个角色一套状态，换会话语气一致；
- 不按会话（会人格分裂），不用单全局（多 persona 会串）。

### D3 状态维度：2 个演进标量 + 1 个时间派生

- `energy`：熬夜/密度高时衰减，睡眠时段恢复；
- `mood`：向基线回归，负情绪下压；
- `time_context`：**派生不落库**（当前时段 + 距上次交互时长 → 深夜/清晨/午休）。
- 不做「饥饿/健康」：没有真实事件源，模型会编造。
- 表里留 `extra_json`，以后加维度不改 schema。

### D4 策略可视化：先只读，只加一个「本次判定纠正」

- 只读：判定来源分布、相似度分布、关系张力趋势、角色状态；
- 唯一写操作 `POST /judge/override`：一次性覆盖下一轮判定，10 分钟 TTL、用掉即删、写审计；
- 人格锁定不做（用面板的 `persona_mode` 默认值满足大部分需求）。

### D5 顺序：先补运行时验证，再上功能

本项目历史故障几乎都是「单测绿、真机不生效」（handler 绑定、组件类型枚举、保存配置盖默认值）。
因此 M0 必须先把真机 `skipped=0` 补上，再进入 M1。

---

## 3. 里程碑

| 里程碑 | 内容 | 版本 | 依赖 |
| --- | --- | --- | --- |
| M0 | 真机运行时验证归零 | — | 无 |
| M1 | 角色状态层（P1） | `v0.9.0-preview.1` ✅ | M0 |
| M2 | 主动行为钩子（P1） | `v0.9.0-preview.2` ✅ | M1 |
| M3 | 表达编排钩子（P2） | `v0.9.0-preview.3` ✅ | M1 |
| M4 | 策略可视化（P2，只读 + 一次性纠正） | `v0.9.0-preview.4` ✅ | M1–M3 |
| M5 | 拓展注册机制（P3） | `v0.9.0-preview.17` ✅ | M2/M3 稳定 |
| M6 | 平台兼容性声明（P3） | `v0.9.0-preview.17` ✅ | M4 |

---

## 4. M0 · 真机运行时验证归零

> 状态：**已验收**（2026-12-05，真机 AstrBot 4.29.4 / Python 3.12.4，命令与期望输出见
> `docs/TESTING.md` §3.5「真机单测」）。

**目标**：在真机上让 20 项「接线层」单测真正执行（`Ran N tests … OK (skipped=0)`）。

- 在真机 `PYTHONPATH` 里加上 AstrBot 的 `backend/app`，确认 `import astrbot` 可用；
- 跑全量单测并记录 `skipped` 数；
- 若某些用例确实无法在真机跑（依赖本机路径），改用 `skipUnless` 的显式环境检测，并在 TESTING 记录原因；
- 产出：TESTING 增加「真机单测」一节（命令 + 期望输出）。

**验收**：真机全量 `OK (skipped≤3)`，且每条 skip 都有可解释原因。

---

## 5. M1 · 角色状态层

> 状态：**已实现于 `v0.9.0-preview.1`**（默认关闭）。代码：`ctm/character.py`、
> `ctm/sql/003_character_state.sql`；测试：`tests/test_character.py`、
> `tests/test_injection_snapshot.py`。

### 5.1 模块与数据

`ctm/character.py`：

```python
@dataclass(frozen=True)
class CharacterState:
    persona_key: str
    energy: float          # 0..1
    mood: float            # 0..1，0.5 为基线
    updated_at: float
    reasons: tuple[str, ...]   # 最近 3 条演进原因（可解释）
    extra: dict[str, float]    # 预留扩展
```

演进函数（纯函数、确定性）：

- `advance(state, now, cfg)`：按小时衰减/恢复 + 睡眠时段加速恢复；
- `apply_turn(state, signal, decision, cfg)`：深夜扣精力、负情绪压心情、长话题轻微降精力；
- 全部 clamp 到 `0..1`，`reasons` 只保留最近 3 条。

### 5.2 存储

新增 `ctm/sql/003_character_state.sql`，`SCHEMA_VERSION` 2 → 3：

```sql
CREATE TABLE IF NOT EXISTS character_state (
  persona_key TEXT PRIMARY KEY,
  energy REAL NOT NULL,
  mood REAL NOT NULL,
  updated_at REAL NOT NULL,
  reasons_json TEXT NOT NULL DEFAULT '[]',
  extra_json TEXT NOT NULL DEFAULT '{}'
);
```

只增表、不改旧表；迁移幂等，旧库启动自动升级。

### 5.3 配置组 `character`（v0.9.0-preview.3 起默认开启）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `false` | 总开关 |
| `inject` | `true` | 是否注入「角色此刻」段 |
| `energy_decay_per_hour` | `0.06` | 清醒时段每小时精力衰减 |
| `energy_sleep_recover_per_hour` | `0.18` | 睡眠时段每小时恢复 |
| `mood_baseline` | `0.55` | 心情回归基线 |
| `mood_regress_per_hour` | `0.05` | 每小时向基线回归速度 |
| `sleep_start` | `"23:30"` | 大致睡眠时段开始 |
| `sleep_end` | `"07:00"` | 大致睡眠时段结束 |
| `sleep_fuzz_minutes` | `60` | 作息浮动缓冲（分钟） |
| `late_night_energy_penalty` | `0.02` | 深夜每轮额外扣精力 |
| `max_inject_chars` | `60` | 注入段最大字符数 |

### 5.4 注入

`ctm/injection.py` 新增「角色此刻」段（≤ `max_inject_chars`），**与现有预算共用**：
超预算时先丢这段，之后才是长期记忆块。关闭时不产生任何输出。

形如：

```
角色此刻：精力偏低（0.32），心情平稳；现在是深夜，刚熬过一轮长对话。
```

### 5.5 接口

- `/ctm character`：查看当前 persona 的状态与最近演进原因；
- `GET /ctm/character`：页面读取；
- `turn_logs.decision_json` 增加 `character: {energy, mood, time_context, reasons}`。

### 5.6 测试

- 演进数学（假时钟）：衰减、睡眠恢复、回归、clamp、跨天；
- `persona_key` 隔离：两个 persona 互不影响；
- 关闭时：注入快照与基线**完全一致**（新增 `tests/test_injection_snapshot.py`）；
- 迁移：`user_version 2 → 3` 幂等、旧库可启动；
- 预算不足：整段丢弃且不报错。

**验收**：开启后同一句话在 `energy=0.9` 与 `0.2` 下注入不同；关闭时 217 项全绿且注入快照不变。

---

## 6. M2 · 主动行为钩子

> 状态：**已实现于 `v0.9.0-preview.2`**（默认关闭）。代码：`ctm/proactive.py`、
> `ctm/sql/004_proactive.sql`；测试：`tests/test_proactive.py`。

### 6.1 数据结构

`ctm/proactive.py`：

```python
@dataclass(frozen=True)
class ProactiveIntent:
    id: str
    session_id: str
    persona_key: str
    kind: str            # tension | promise | follow_up
    content_hint: str    # 可引用的事实（承诺原文/任务条目）
    due_at: float
    confidence: float
    reason: str
    created_at: float
    status: str          # pending | acked | sent | expired | skipped
```

新增表 `proactive_intents`（迁移 004），保留 30 天后清理；`plugin_meta` 记录每会话 `last_sent_at`。

### 6.2 候选源（复用现有数据，不新建存储）

| kind | 来源 |
| --- | --- |
| `tension` | `relationship_state.tension ≥ proactive.tension_threshold` |
| `promise` | `relationship_state.pending_promises`（未完成） |
| `follow_up` | `lt_memories` 中 `kind='task'` 且未过期 |

### 6.3 闸门（顺序执行，任一失败即跳过并记原因）

1. `enabled`；2. 静音时段；3. 会话 48h 内有活动；4. 静默 ≥ `min_silence_hours`；
5. 距上次主动 ≥ `min_interval_hours`；6. 当日 ≤ `daily_cap`；7. `energy ≥ energy_floor`；
8. 置信度 ≥ 阈值；9. 去重（同 session+kind 每日一次）。

### 6.4 内容生成

- **默认模板**：用 `content_hint` 组装（“上次你说 X，后来怎么样了？”），带 persona 语气词；
- 可选一次润色：`proactive.polish_provider_id`（空=不润色），失败回退模板；
- 不在此阶段引入随机文本。

### 6.5 投递

1. 意图先落库（审计 + 去重依据）；
2. 若宿主插件注册了 `on_ctm_proactive_intent(intent)` → 交给宿主，状态 `acked`；
3. 否则（`proactive.self_send=true`）由 CTM 调用 `Context.send_message` 发回原会话，状态 `sent`；
4. 发送失败 → `WARN_PROACTIVE_SEND`，最多重试 1 次，随后 `skipped`；
5. 页面 `GET /ctm/intents`、`POST /ctm/intents/ack`（仅管理员）。

### 6.6 配置组 `proactive`（v0.9.0-preview.3 起默认开启）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `false` | 总开关 |
| `self_send` | `true` | 无宿主时的投递方式 |
| `quiet_hours` | `"23:00-08:00"` | 静音时段 |
| `quiet_fuzz_minutes` | `30` | 静音边界缓冲（分钟） |
| `min_silence_hours` | `8` | 用户沉默多久才考虑主动 |
| `min_interval_hours` | `24` | 两次主动的最小间隔 |
| `daily_cap` | `1` | 每日上限 |
| `tension_threshold` | `0.6` | 张力候选阈值 |
| `energy_floor` | `0.3` | 精力低于它不主动 |
| `sources` | `["promise","tension"]` | 启用的候选源 |
| `polish_provider_id` | `""` | 可选润色模型 |
| `callback_plugins` | `[]` | 允许接管的宿主插件名 |

### 6.7 测试（全部假时钟，无真实 sleep）

- 闸门矩阵：每道闸门单独否决、组合通过；
- 去重与 reload：同一意图不重复发送；
- `self_send=false` 且无宿主 → 只落库；
- 宿主回调抛异常 → 不影响主链路，降级为落库；
- **断言无平台调用**：`self_send=false` 时 `Context.send_message` 调用次数为 0。

**验收**：模拟 24 小时，产生意图数 ≤ `daily_cap`；关闭时行为与 M1 完全一致。

---

## 7. M3 · 表达编排钩子

> 状态：**已实现于 `v0.9.0-preview.3`**（默认开启，可关闭）。代码：`ctm/expression.py`；
> 测试：`tests/test_expression.py`。

- `TurnDecision` 增加 `expression: dict | None`：`{segment: bool, soften: bool, emoji_intent: str, reason: str}`；
- 由 `persona_mode` + 角色状态推导（例：comfort → 软化；playful → 允许表情意图）；
- 通过 `event.set_extra("ctm_expression", …)` 暴露，可选回调 `on_ctm_expression`；
- 配置组 `expression`；关闭时字段为 `None`（v0.9.0-preview.3 起默认开启）；
- **不内置 TTS/表情包渲染**，只输出意图；
- 测试：人格模式映射、关闭时 `to_dict()` 无该字段。

---

## 8. M4 · 策略可视化（只读 + 一次性纠正）

> 状态：**已实现于 `v0.9.0-preview.4`**。代码：`ctm/strategies.py`、`ctm/overrides.py`；
> 测试：`tests/test_strategies.py`；页面「同行空间」新增「策略」分区。

只读接口：

| 路由 | 内容 |
| --- | --- |
| `GET /strategies` | 判定来源分布、相似度分桶、最近原因链 |
| `GET /relation` | 张力时间序列（从 `turn_logs.decision_json` 抽取） |
| `GET /character` | 角色状态（M1） |

唯一写接口：

- `POST /judge/override`：`{session_id, action}` 一次性覆盖下一轮判定；
  10 分钟 TTL、用掉即删、写审计；仅管理员；`auto` 模式下可用但不会跳过冷却。

页面：现有「同行空间」加「策略」分区，**默认只读**；不提供人格锁定。

测试：鉴权 403、覆盖只生效一轮、TTL 过期失效、并发点击只生效一次。

---

## 9. M5 · 拓展注册机制（P3）

> 状态：**已实现**（`v0.9.0-preview.17`，`ctm/registry.py`，契约见 `docs/EXTENDING.md`）。

- `ctm/registry.py`：`register_candidate_source(fn)`、`register_expression_modifier(fn)`、`unregister_all()`；
- 纯函数契约，异常吞噬并记 WARN，单个拓展失败不影响主链路；
- 未注册时行为与 M2/M3 默认关闭一致；
- 接口在 M2/M3 稳定后冻结；文档写清入参/出参/线程模型。

---

## 10. M6 · 平台兼容性声明（P3）

> 状态：**已实现**（`v0.9.0-preview.17`，`ctm/capabilities.py` + `GET /capabilities`，矩阵见 `docs/PLATFORMS.md`）。

- 在 `aiocqhttp`（已实测）、`qq_official`、`telegram` 上验证四类消息：纯文本 / 图片 / 引用 / 文件；
- 记录 `media_count`、聚合行为、主动发送能力差异；
- README 增加「平台兼容性」表；TESTING 增加巡检用例；
- 代码只做能力探测（无图片能力时不让媒体窗口空转），不加平台分支。

---

## 11. 交叉工程要求

1. **回归护栏**：新增 `tests/test_injection_snapshot.py`，锁定「全部新开关关闭」时的注入输出。
2. **迁移**：每个里程碑一个 `00N_*.sql` + `SCHEMA_VERSION` 递增；旧库升级测试（2→3→4）。
3. **文档**：README 配置表、TESTING 版本行、CHANGELOG、交接文档（本地）。
4. **CI**：新测试优先纯标准库；AstrBot 依赖用例用 `skipUnless`。
5. **预算**：所有新注入段共享现有 token 预算；超预算按「角色状态 → 长期记忆 → 短期记忆」顺序丢。

---

## 12. 风险与对策

| 风险 | 对策 |
| --- | --- |
| 主动消息打扰 | 默认关 + 静音/每日 1 条/静默 8h/状态门 + 只回原会话 |
| 发送重复（reload） | 意图状态机 + `last_sent_at` 持久化 |
| 状态导致提示词膨胀 | 单段 ≤ 60 字 + 共享预算 + 超预算先丢 |
| 多 persona 串状态 | `persona_key` 主键 + 隔离测试 |
| 迁移损坏旧库 | 只增表/列、幂等、升级测试、启动前备份提示 |
| 一次性 override 被滥用 | 仅管理员、TTL 10 分钟、审计日志 |

---

## 13. 不在本路线图内

- TTS / 表情包 / 图片生成；
- 平台适配器、跨平台同步；
- 让 CTM 变成「全能陪伴框架」；
- 自动修改用户已有记忆/关系数据（除已有的 `popped` 等迁移）。

---

## 14. 附：版本节奏

```
v0.8.6             当前市场版
v0.9.0-preview.1   M1 角色状态层 ✅
v0.9.0-preview.2   M2 主动行为钩子 ✅
v0.9.0-preview.3   M3 表达编排钩子 ✅
v0.9.0-preview.4   M4 策略可视化（只读 + 一次性纠正）✅
v0.9.2-preview.1   M5 拓展注册
v0.9.3             M6 平台兼容性 + 转正式候选
```

> 每个预览版都必须：全量单测通过、更新 CHANGELOG/README/TESTING、真机 reload 一次验证、
> 再决定是否进入下一里程碑。
