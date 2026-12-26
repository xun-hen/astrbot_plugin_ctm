"""存储实现暂由既有 Store / LongTermStore 提供（仍是过渡门面，不改变 schema）。"""

from ...store import Store
from ...longterm.store import LongTermStore

__all__ = ["Store", "LongTermStore"]
