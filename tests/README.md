# CTM 测试

```bash
# 全量（装了 AstrBot 时会额外跑接线测试）
python -m unittest discover -s tests -p "test_*.py"

# 纯标准库子集（无 AstrBot 环境，CI 用）
PYTHONPATH="<工作区根>" python -m unittest discover -s tests -p "test_*.py"
```

**完整测试流程见 [../docs/TESTING.md](../docs/TESTING.md)**（L0 静态 → L1 单测 →
L2 功能验收 → L3 真机部署 → L4 故障注入 → L5 24h 观察，含用例表与记录模板）。

| 文件 | 覆盖 |
| --- | --- |
| `test_ctm.py` | 配置一致性、相似度、SQLite、话题软边界、记忆装箱、归档重试、长期记忆 |
| `test_import.py` | 接线导入 smoke + handler 必须是类方法（需 AstrBot，否则跳过） |
| `test_bindings.py` | handler 绑定自检（防静默不派发） |
| `test_modes.py` | off/mark/hint/auto 与注入开关 |
| `test_adaptive.py` | 自适应防抖窗口学习 |
| `test_topic_features.py` | 消息聚合、启发式判定各分支 |
| `test_archiver_summary.py` | 四段式摘要、整段 transcript、回退 |
| `test_selfcheck.py` | 自检判定（6 固定项 + 可选：会话项 / 功能闭环项） |
| `test_entry_and_fallback.py` | 入口 / 兜底 / 注入端到端（需 AstrBot） |
| `test_v060_improvements.py` | Overlap 相似度、stale、fallback slot、召回切分、episode、标题回填、清理持久化 |
| `test_v070_improvements.py` | 短消息上下文、同义合并、测试会话清理、`/ctm why`、共享预算 |
| `test_v071_fixes.py` | 合并覆盖旧值、purge 管理员门、标题标点收尾、兜底 Overlap |
| `eval_topic_detection.py` | 非单测：用真实历史标定启发式阈值（混淆矩阵 / F1 / LLM 占比） |

测试不连接真实平台、真实模型或网络；SQLite 一律使用 `tempfile` 临时目录。
