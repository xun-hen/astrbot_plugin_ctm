# 记忆模块化重构（实现记录）

> 2026-12-26 · 本分支 `private/preview.31`（不推送 GitHub）· 基线 `private/preview.30`。

## 先说审计结论

原方案假设 CTM 已有 BM25 / 向量 / 图谱 / RRF / Reranker / agentic 多轮检索。
当前仓库里**没有这些实现**；实际只有两路：

- 短期记忆 `ctm/memory_store.py`：关键词/文本相似度 + 情绪显著性 + 新近度 + 使用衰减；
- 长期记忆 `ctm/longterm/`：`retriever.py` 的 lexical/importance/recency 打分、槽位去重、预算打包。

本次没有伪造不存在的 BM25/向量/图谱/RRF/Reranker 文件；按现有两路记忆落地下面的模块化与四笔功能债。
`memory/agentic/` 是新增的可选分页召回（默认关），不是把已有 agentic 搬过来。

## 已落地目录

```text
ctm/shared/types.py              RecallRequest / RecallResponse / WriteEvent / RevokeRequest ...
ctm/core/memory_caller.py        core 访问 memory 的唯一入口
ctm/memory/__init__.py           只导出 recall / write / revoke
ctm/memory/recall/
  shortterm.py                   现有 MemoryStore 的适配器（统一候选/消耗）
  longterm.py                    现有 LongTermMemory.recall 的适配器
  conflict.py                    极性/数值/同槽位冲突标记（只标记不消解）
  fusion.py                      多路结果去重合并
ctm/memory/write/
  extract.py                     角色扮演/反讽拦截 + observe_turn 入队
  confidence.py                  反讽/角色扮演置信度策略
  revoke.py                      forget → RevokeResult
ctm/memory/agentic/
  budget.py                      AgenticBudget（每轮 consume 立即累计）
  session.py                     cursor 编解码 + 每轮记录
  __init__.py                    可选的分页 agentic 召回（默认关）
ctm/memory/logs.py               memory_diag / merge_diag
ctm/memory/store/__init__.py     兼容门面，暂导出既有 Store / LongTermStore
```

## 接线

- `main.on_message`：短期召回改为 `memory_caller.recall_short()`；返回的 `degraded` 写日志与 `memory_diag`；
  决策中 `memory_consumed_tokens` 写实际保留项 token（装箱后）。
- `main._inject_longterm`：改为 `memory_caller.recall_long()`；返回 `degraded` / `conflict_flags` /
  每轮 agentic 数据进 `memory_diag`；`_apply_longterm_decision` 把消耗累加到 `TurnDecision.memory_consumed_tokens`。
- `main._observe_longterm`：改为 `memory_caller.write_longterm()`；从 `decision.intent` 读 `irony`，
  从文本标记读角色扮演，拦截后不进入长期抽取队列。
- `main.memory_search_tool / memory_save_tool / memory_forget_tool` 以及 `/ctm longterm delete` 改走 caller。
- 新增 `/ctm forget <id前缀>`（`memory.revoke()`）；`/ctm why` 新增显示：
  `记忆消耗`、`记忆召回：降级（策略=empty）原因`、`记忆冲突`、`agentic 轮次`。
- `TurnDecision.to_dict()` 新增可选字段 `memory_consumed_tokens`、`memory_diag`（默认不输出，旧快照不变）。

## 四笔功能债

| 功能债 | 当前实现 |
| --- | --- |
| 失败降级 | 短期 `MemoryStore.last_error` → `RecallResponse.degraded=True`；长期 timeout/异常写 `last_recall.degraded/reason/strategy=empty`；`memory_diag` 与 `/ctm why` 可见；不静默吞掉 |
| 冲突标记 | `recall/conflict.py`：文本重合且（否定极性不同，或同槽位数值不同）才打 `conflict_flags`；长上下文会在记忆块尾部追加 `[记忆冲突标记]`，短期在 `_inject_decision` 追加；`/ctm why` 可见 |
| 写入撤销 | `memory/write/revoke.py` → `long_backend.forget()`；`/ctm forget` 与 `/ctm longterm delete` 都走 caller |
| 预算回写 | `TurnDecision.memory_consumed_tokens`（短期装箱后保留项 + 长期实际注入 token）；`agentic_rounds` 每轮 `consumed_tokens` 立即累计；`memory_diag.consumed_tokens` 按通道汇总 |

## 配置

- `longterm.recall.allow_agentic` 默认 `false`
- `longterm.recall.agentic_budget_tokens` 默认 `400`
- `longterm.recall.agentic_max_rounds` 默认 `2`
- 其余既有配置不变；`memory/__init__.__all__` 只有 `recall / write / revoke`。

## 测试

新增 `tests/test_memory_modules.py`（20 个用例）：模块边界（memory 不导 core、core 仅 caller 导 memory、只导出三入口）、
短期/长期统一响应、超时/异常 degraded、冲突标记不消解、反讽/角色扮演不写入、撤销、预算消耗与 agentic 游标/轮次累计、
`/ctm why` 可见性。全量 468 tests OK（改动前 448）。

## 已明确没做/留作下一阶段

- 原 `ctm/memory_store.py`、`ctm/longterm/*` 仍保留在旧路径作为实现/兼容层；没有把 Storage 文件物理搬进 `memory/store/`。
- 短期归档写入（summary/assertion/episode）仍走 `Archiver → MemoryStore.save_*`，没有纳入 `memory.write`。
- 没有 BM25/vector/graph/RRF/Reranker 可搬；没有 `use_new_recall_path` 双路径开关（旧路径已是同一套后端，回滚靠 git）。
- `refactor/stage*` 做的是其他模块的行为保持重构；本分支基于 `private/preview.30`，不要直接覆盖它。
