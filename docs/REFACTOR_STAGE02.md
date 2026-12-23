# 阶段2重构说明（R3 / R4 / R5 / R6）

基线：`refactor/stage01` `fdf3bb9`（`v0.9.0-preview.26`）；分支：`refactor/stage2`；版本：`v0.9.0-preview.27`。
不触碰 `main` / `preview`。

## 提交

| 候选 | 提交说明 | 主要文件 |
|---|---|---|
| R3 | 命令层 → 页面 API → 自检，逐个文件改用公开只读门面 | `ctm/commands.py`、`ctm/web_api.py`、`ctm/selfcheck.py`、`main.py`、`ctm/archiver.py` |
| R6 | 长期记忆槽位冲突/槽位更新/同义合并抽取 | `ctm/longterm/retriever.py`、`ctm/longterm/manager.py` |
| R4 | `on_message` 判定与意图解析助手抽取（调用顺序保持不变） | `main.py` |
| R5 | 认证 PBKDF2/读写移到线程并串行化 | `ctm/auth.py`、`ctm/web_api.py` |

## 验证

- 纯标准库全量：`Ran 439 tests ... OK (skipped=37)`
- AstrBot 4.26.5 本地全量：`Ran 439 tests ... OK`
- golden 8 项全部通过

## 未做/另案

- R8-B `ActivePluginSlot`：外部宿主对 `_ACTIVE_PLUGIN` 的兼容性未确认，保留 R8-A 现状。
- R10 前端页面：另开阶段。
- 其余同步 SQLite 访问的全面线程化、SQLite schema/事务/WAL 不变。
