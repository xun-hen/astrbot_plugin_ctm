# 阶段 0+1 重构说明（R0 / R1 / R2 / R7 / R9）

基线：`preview` `fc900d2`（`v0.9.0-preview.24`）；同步 `preview.25` 文档后，重构分支版本号为 `v0.9.0-preview.26`；分支：`refactor/stage01`；不触碰 `main`。
本阶段只做行为保持重构与护栏，不改变配置键、命令/接口输出、数据 schema、依赖与异步语义。

## 提交（每个候选独立提交，可单独 revert / cherry-pick）

| 候选 | 提交说明 | 主要文件 |
|---|---|---|
| R0 | 配置默认值与 schema 叶子键快照；后续补充 v5→v6 迁移夹具与延迟基线 | `tests/test_refactor_guardrails.py`、`tests/fixtures/refactor/`、`tests/bench_refactor.py` |
| R1 | 拆分六组配置解析助手；`load_config` 387 → 91 行；默认值快照不变 | `config.py` |
| R2 | 统一模型调用（超时/异常）与 JSON 提取；保留 prompt/重试/解析语义 | `ctm/model_io.py`、`ctm/topic_judge.py`、`ctm/intent/llm_judge.py` |
| R7 | 拆分话题启发式结果构造与标记检测，新增 12 例启发式 golden 快照 | `ctm/topic_judge.py`、`tests/test_refactor_guardrails.py`、`tests/fixtures/refactor/heuristic_golden.json` |
| R9 | 统一范围整数解析与 id 归一化（严格/宽松两种旧语义保持） | `ctm/params.py`、`ctm/web_api.py`、`ctm/commands.py` |

## 验收记录

- 纯标准库：`Ran 436 tests ... OK (skipped=37)`（18.3s）
- AstrBot 4.26.5 本地运行时（`PYTHONPATH` 指向 `astrbot_plugin_ctm` 与 AstrBot `backend/app`）：`Ran 436 tests ... OK`（29.2s，0 skipped）
- 真机 AstrBot 4.30.3：已部署本分支临时测试包并跑全量——`Ran 436 tests ... OK`（180.969s）；reload 成功，`/health` 表 17、自检通过；`/auth/status` 保留账户 `xunhen`；登录页 HTTP 200（28,142B）
- 真机手动 UI 点测（登录/注册/后台/退出、典型消息/EVL 分段发送）仍需维护者在面板确认后再进 R8
- 旧库迁移夹具：v5 schema + 样例 sessions/topics → `Store.init()` → `user_version=6`、数据保留、新表存在
- 延迟基线（`python tests/bench_refactor.py`，2000 ops）：
  - load_config(default)：0.12 ms/op
  - heuristic continue：0.015 ms/op
  - heuristic new_topic：0.015 ms/op
  （仅作本机基线，不作为硬门槛）

## 未做（按决策留给后续阶段）

- R3/R4/R5/R6/R8（门面、流水线、存储阻塞、长期记忆、全局状态）
- R10 前端
- 真机部署/回滚演练（阶段 0+1 完成后由维护者按 `docs/TESTING.md` 手动执行）
