# 意图推理 + 表达变异层（EVL）落地计划

> 状态：**规划中，尚未实现**（截至 `v0.9.0-preview.17`）。
> 来源：`CTM 认知与表达增强层开发文档.md`（2026-12-13）。
> 本文只描述下一步怎么做；实现进度会更新在文末「进度」一节。

## 1. 目标

在现有决策链路前后各加一层，不改话题判定/防抖核心：

```text
用户消息 → 防抖 → 话题判定
        → [意图推理] 规则 → 模型（并行/合并）→ 融合
        → 人格路由 + 关系微调
        → TurnDecision（含 intent）
        → 注入主 LLM
        → 主 LLM 生成
        → [EVL] 模糊/碎化/语气词/受控不完美（可选打字节奏）
        → 返回并归档
```

- 意图层：产出结构化 `IntentResult`，软约束注入（3–5 行、≤150 字），驱动人格与关系。
- EVL：只做后处理，**不引入原文没有的新语义**，可一键关闭。
- 默认值：**预览版默认开启**（见 §4）；正式版/市场版后续再评估默认值。
- 约束：零第三方依赖、关闭时行为与旧版一致、所有新注入共享现有 token 预算。

## 2. 与现有代码的对齐（重要）

| 文档写法 | 本仓库实际 | 决定 |
|---|---|---|
| 根目录 `intent/`、`expression/` | 代码在 `ctm/`；已有 `ctm/expression.py`（M3 表达意图） | 新模块放 `ctm/intent/`、`ctm/evl/` |
| EVL 配置组叫 `expression` | `_conf_schema.json` 已有 `expression` 组（仅 `enabled`） | 新配置组叫 `evl`；`expression` 保持 M3 语义不变 |
| `LLMResponse.text` | AstrBot 用 `completion_text` / `result_chain` | EVL 改 `completion_text`；typing 分段需先验证发送能力 |
| `TypingController` 延迟发送 | `on_llm_response` 没有发送节奏控制点 | 先只做切分；真实延迟默认关闭，验证后再开 |

接线点：

- 意图推理放在**话题判定之后、`cognition.decide` 之前**；
- 三个 `decide` 调用点统一走一个 `_build_decision` 辅助函数，避免三处各写一遍；
- EVL 在 `on_llm_response` **归档之前**执行，归档/长期抽取用最终展示文本；
  原始文本只写 DEBUG 日志，避免记忆与用户实际看到的话不一致；
- 注入顺序：现有话题/关系/记忆 → 角色状态 → 意图段（追加在末尾，避免冲淡前文）。

## 3. 分阶段计划

> 原文档 M1–M5 与本仓库已完成的 M5/M6 重名，这里改用 P0–P5。

### P0 · 契约与骨架（约 2–3 天）

- `IntentResult` / `EmotionState` / 枚举 / 校验；
- `ExpressionContext` / `BaseVariator` / `Pipeline` 骨架；
- `TurnDecision.intent` 字段与 `to_dict()` 规则（关闭时不出现）；
- 配置组 `intent` / `evl` 与 schema（①–⑫ 分组，高级项折叠）；
- 金样本与「全关快照」测试。

**验收**：单测全绿；关闭时注入逐字节不变；旧配置可加载。

### P1 · 规则层 + EVL 基础（约 3–4 天）

- 规则：请求/拒绝/不满/致谢道歉/保守反讽；每条带正例 + 反例；
- 规则命中注入；低置信只输出「意图不明确，可先简短确认」；
- EVL 先接 Fuzzer（时间/数量模糊）；
- `/ctm expression off` 会话级逃生舱；
- 埋点：规则命中率、注入字数、EVL 修改率。

**验收**：规则单测全过；开启后可读、可关闭；关闭时输出不变。

### P2 · 模型层 + 融合 + 其余变异器（约 1–1.5 周）

- 复用话题判定的 provider 调用，**先并行** `asyncio.gather`，不做串行追加；
- JSON 解析、枚举过滤、3s 超时、失败 fallback、同防抖窗口缓存；
- 融合层四象限 + 低置信降级；
- Fragmenter / Filler / Imperfection；
- 50 条试标 → 100 条评估。

**验收**：`dialogue_acts` F1 ≥0.65；高危误判 ≤10%；P95 增量 <200ms；EVL 单测全过。

### P3 · 人格路由 + 关系联动 + EVL 联动（约 1–1.5 周）

- `persona_router`：**前 2–3 天影子模式**（只记录建议，不切），确认冲突率后生效；
- 最小驻留 2 轮、低置信不切；
- 关系微调：`mild_pressure/giving_face/testing/bonding/distancing`，幅度小于话题驱动；
- EVL 按 `personality_mode / intimacy / tension` 调概率；`serious/comfort` 禁用 playful 语气词；
- `/ctm why` 与页面显示意图/路由建议（只读）。

**验收**：影子模式可统计；正式切换无频繁跳变；EVL 无语义漂移。

### P4 · 合并调用 A/B + Typing + 观测（约 3–5 天）

- 合并意图进话题判定调用，A/B 话题判定准确率；下降 >3pp 回退并行；
- Typing：先验证 AstrBot 是否支持分段发送；不支持则只做切分，不加延迟；
- `/ctm intent why` 诊断；延迟/调用率/降级率指标。

**验收**：P95 增量 <150ms；模型调用率 <50%；typing 不影响默认链路。

### P5 · 评估与灰度（约 1 周）

- 标注集扩到 300 条；高危误判单独统计；
- hard negative 回灌（“我不是这个意思/你误会了”）；
- 注入与 EVL 人工评分；
- 文档、CHANGELOG、真机部署与回滚演练。

**验收**：高危误判 ≤5%；注入评分 ≥4/5；EVL 可一键关闭；回滚无残留。

总计约 **4–6 周**（单人全职估算；可并行压到 3–4 周）。

## 4. 配置与默认值

**预览版默认开启**，所有开关都可关闭；正式版/市场版后续再定默认值。

| 键 | 预览默认 | 说明 |
|---|---|---|
| `intent.enabled` | `true` | 总开关；关闭后不推理、不注入 |
| `intent.rules_enabled` | `true` | 规则层（<5ms，零成本） |
| `intent.inject` | `true` | 是否注入 `[本轮意图分析]` |
| `intent.model_mode` | `parallel` | P2 先并行；P4 可切 `merged` |
| `intent.provider_id` | 空 | 空=沿用会话模型；可指定便宜模型 |
| `intent.timeout_seconds` | `3.0` | 超时返回 None，走规则/fallback |
| `intent.confidence_threshold` | `0.5` | 低于它不切人格，注入只给澄清建议 |
| `intent.persona_router` | `true`（P3 起） | 先影子 2–3 天再生效 |
| `intent.relation_nudge` | `true` | 意图驱动关系微调 |
| `evl.enabled` | `true` | EVL 总开关 |
| `evl.fuzzer.probability` | `0.35` | 精确→模糊 |
| `evl.fragmenter.min_sentence_length` | `24` | 超过才考虑碎化 |
| `evl.filler.base_rate` | `0.15` | 语气词基础概率 |
| `evl.imperfection.enabled` | `false` | 受控不完美默认关，验证后再开 |
| `evl.typing.enabled` | `false` | 打字节奏默认关，先验证发送能力 |

关闭方式：

- 全局：`intent.enabled=false`、`evl.enabled=false`；
- 当前会话：`/ctm expression off`（EVL 逃生舱）；
- 配置页在「意图推理」与「表达变异层」两组，高级项默认折叠。

## 5. 文件级改动清单

```text
ctm/intent/
  schema.py        IntentResult / EmotionState / 枚举 / 校验
  rules.py         规则层
  llm_judge.py     模型调用（并行优先；合并留开关）
  fusion.py        规则+模型融合、低置信降级
  persona_router.py 影子模式 + 驻留防抖
  relation.py      意图驱动关系微调
  inject.py        3–5 行 ≤150 字注入
  metrics.py       命中率/延迟/降级率

ctm/evl/
  context.py       ExpressionContext
  pipeline.py      调度 + 开关 + 逃生舱
  variators/       base / fuzzer / fragmenter / filler / imperfection
  typing.py        切分（真实延迟待验证）

ctm/cognition.py   TurnDecision.intent + to_dict
ctm/injection.py   意图段追加，共享预算
config.py          intent / evl 解析
_conf_schema.json  新分组，预览默认开
main.py            决策前推理、响应后 EVL、命令/诊断
ctm/commands.py    /ctm intent、/ctm expression off
ctm/web_api.py     意图/路由只读诊断
tests/             test_intent_*.py、test_evl_*.py、快照与集成
docs/INTENT_EVL_PLAN.md 本文件
```

## 6. 测试与评估

- 规则：每条正例 + 反例；覆盖“能不能别说了”这类反例；
- 模型：mock provider 的正常/非法枚举/超时/解析失败/空返回；
- 融合：规则+模型、仅规则、仅模型、都空四象限；
- 注入：≤150 字、3–5 行、字段缺失省略、关闭时逐字节不变；
- 路由：影子模式不改变决策、驻留 2 轮、低置信不切；
- EVL：每个 Variator 的正则/长度/模式限制；serious/comfort 不出现 playful；
- 集成：fake event 全链路；AstrBot 钩子用例 `skipUnless`；
- 评估：50 → 100 → 300 条；高危误判单独统计；话题判定 A/B；
- 性能：规则 P50/P95、模型并行增量、EVL 耗时、typing 分段数。

## 7. 风险与对策

| 风险 | 对策 |
|---|---|
| 合并调用拉低话题判定 | P4 才合并；先并行；>3pp 自动回退 |
| 人格模式乱切 | 先影子 2–3 天；低置信不切；最小驻留 2 轮 |
| EVL 改语义 | 只允许切分/标点/白名单语气词/预定义自更正；金样本人工复核 |
| 注入干扰主 LLM | 硬限 150 字；低置信只一行；关闭时零输出 |
| Typing 体验 | 默认关；先验证发送能力，做不到只切分不加延迟 |
| 标注成本 | 50 条校准口径，再扩 300 条 |

## 8. 下一步

1. 确认命名与默认值（本文件 §2/§4 为建议方案）；
2. 先做 **P0 + P1**：骨架、规则层、注入、EVL Fuzzer，预设开关默认开但可一键回退；
3. 每阶段更新本文件「进度」与 `CHANGELOG.md`，版本继续 `v0.9.0-preview.18+`。

## 9. 进度

- [x] EVL 分句器（Fragmenter）与 `on_llm_response` 接线（preview.18，先于契约/规则层落地）
- [x] P0 契约与骨架（IntentResult/EmotionState、TurnDecision.intent、intent/evl 配置组已落）
- [x] P1 意图规则层 + 软约束注入（preview.19；模型层与人格/关系联动仍在 P2/P3）
- [x] EVL 聊天化分句（preview.22）+ 语气词 Filler（preview.20）+ 分段发送 Typing（preview.21）
- [x] P2 模型层 + 融合 + 变异器（preview.23；Fuzzer/Imperfection 已接入，人工标注集待补）
- [x] P3 人格路由 + 关系联动（preview.24；影子模式可开）
- [x] P4 合并调用（model_mode=merged）+ Typing 分段发送（preview.21–24；A/B 需真实样本对照）
- [ ] P5 评估与灰度
