"""agentic recall 的轮次/Token 配额：每轮结束就累计，不最后一次性回传。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AgenticBudget:
    total_tokens: int = 400
    max_rounds: int = 2
    used_tokens: int = 0
    rounds: int = 0

    def can_start(self) -> bool:
        if self.rounds >= max(1, int(self.max_rounds)):
            return False
        if self.rounds == 0:
            return True
        return self.used_tokens < max(1, int(self.total_tokens))

    def consume_round(self, tokens: int) -> int:
        self.rounds += 1
        self.used_tokens += max(0, int(tokens))
        return self.used_tokens

    @property
    def remaining(self) -> int:
        return max(0, int(self.total_tokens) - self.used_tokens)
