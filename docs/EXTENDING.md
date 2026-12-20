# 拓展注册机制（M5）

宿主插件可以在**不修改 CTM** 的前提下注册两类只读扩展。实现见 `ctm/registry.py`。

> 注册请在宿主插件初始化阶段完成；运行中注册虽然允许，但不保证与正在进行的扫描同步。

## 1. 候选来源 `register_candidate_source`

```python
from astrbot_plugin_ctm.ctm import registry

@registry.register_candidate_source
def my_source(context: dict) -> list[dict]:
    return [
        {
            "session_id": "webchat:Friend:u1",  # 必填，原会话
            "kind": "my_kind",                   # 必填，≤32 字符
            "content_hint": "明天要考试",         # 必填，≤80 字符
            "confidence": 0.9,                   # 可选，0..1，默认 0.6
            "persona_key": "",                   # 可选，空=按会话解析
            "reason": "my_source",               # 可选，审计原因
        }
    ]
```

- **调用时机**：主动行为每次扫描（默认每 10 分钟）调用一次，在事件循环里**同步**执行。
- **入参 `context`**（只读快照）：
  - `now: float`：本次扫描时间戳；
  - `relationships: list[dict]`：最近 200 条关系快照；
  - `tasks: list[dict]`：活跃长期任务（最多 100 条，可能为空）；
  - `sources: tuple[str, ...]`：配置里启用的内置来源。
- **出参**：可迭代的 mapping 列表；单个来源最多接收 50 条，非法条目丢弃。
- **闸门**：拓展候选与内置候选走完全相同的静音/每日上限/精力门/置信度门，
  不会因为没有经过内置来源而绕过限制。
- **失败隔离**：来源抛异常只记 WARN，跳过该来源，不影响内置候选和其它拓展。
- **禁止**：I/O、`await`、写库、阻塞调用、修改传入的快照。

## 2. 表达微调 `register_expression_modifier`

```python
@registry.register_expression_modifier
def warmer(expression: dict, context: dict) -> dict | None:
    if context.get("persona_mode") == "comfort":
        return {"soften": True, "emoji_intent": "warm", "reason": "host:comfort"}
    return None
```

- **调用时机**：每轮决策产出表达意图后、写入 `TurnDecision.expression` 前，同步调用。
- **入参**：
  - `expression`：当前意图 `{segment, soften, emoji_intent, reason}`；
  - `context`：`{persona_mode: str, character: CharacterState | None}`。
- **出参**：`None` 表示不修改；mapping 只接受四个键，其它键被忽略：
  - `segment: bool`、`soften: bool`、`emoji_intent: str`、`reason: str`（追加）。
- **失败隔离**：异常只记 WARN；非法类型忽略。
- **边界**：只输出意图，不负责渲染/分段发送；宿主可继续用
  `on_ctm_expression(expression, decision)` 接管实际表达。

## 3. 生命周期与线程模型

| 操作 | 说明 |
| --- | --- |
| `registry.unregister_all()` | 清空两条注册表（测试/卸载时用） |
| `registry.freeze()` / `unfreeze()` | 冻结/解冻注册；生产默认不冻结，便于宿主初始化顺序 |
| `registry.registered_counts()` | `{"candidates": n, "modifiers": n}`，可写日志/自检 |

- 所有回调在同一事件循环内**串行**执行；不要跨线程共享可变状态。
- 未注册任何拓展时，行为与 M2/M3 默认路径一致（逐字节无新增字段）。
- 扩展代码自身依赖的模型/网络调用请放到宿主自己的异步任务里，回调只做纯计算。
