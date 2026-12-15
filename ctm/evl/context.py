"""表达变异层的上下文（后续 Fuzzer/Filler 也会用到）。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExpressionContext:
    """一轮响应的表达上下文（只读）。"""

    session_id: str = ""
    intimacy: float = 0.0
    tension: float = 0.0
    personality_mode: str = "daily"
    raw_text: str = ""
    message_history_len: int = 0
