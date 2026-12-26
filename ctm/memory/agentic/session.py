"""agentic 游标/多轮状态：core 只透传 cursor / next_cursor，不解析内容。"""

from __future__ import annotations

from dataclasses import dataclass, field


def encode_cursor(offset: int) -> str:
    try:
        value = max(0, int(offset))
    except (TypeError, ValueError):
        value = 0
    return str(value) if value else ""


def decode_cursor(cursor: str) -> int:
    try:
        return max(0, int(str(cursor or "0").strip() or 0))
    except (TypeError, ValueError):
        return 0


@dataclass
class AgenticSession:
    """一次 agentic recall 的游标与轮次记录。"""

    offset: int = 0
    rounds: list[dict] = field(default_factory=list)

    def add_round(
        self, *, round_no: int, consumed_tokens: int, cursor: str
    ) -> dict:
        item = {
            "round": round_no,
            "consumed_tokens": int(consumed_tokens or 0),
            "cursor": str(cursor or ""),
        }
        self.rounds.append(item)
        return item
