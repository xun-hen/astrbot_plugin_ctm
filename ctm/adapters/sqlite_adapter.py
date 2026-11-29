"""默认后端：直接委托给本地 SQLite。

它不是"降级实现"，而是**基准实现**：外部后端的所有行为都应与它对齐，
回归测试也以它为对照。
"""

from __future__ import annotations

from typing import Any

from ..enums import MemoryType
from ..memory_store import RecallItem
from ..store import Store
from .base import AdapterUnavailable

SUMMARY_IMPORTANCE = 0.8
_RECALL_TYPES = (
    MemoryType.SUMMARY.value,
    MemoryType.ASSERTION.value,
    MemoryType.EPISODE.value,
)


class SQLiteAdapter:
    """把 `Store` 包装成 `MemoryAdapter`。"""

    name = "sqlite"

    def __init__(self, store: Store) -> None:
        """初始化。

        Args:
            store: 持久层。
        """
        self._store = store

    async def save_summary(
        self,
        session_id: str,
        topic: str,
        summary: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """写摘要到 memories 表（type=summary）。

        Args:
            session_id: 会话键。
            topic: 话题标题。
            summary: 摘要正文。
            meta: 附加信息（turn_id 等）。

        Raises:
            AdapterUnavailable: 写入失败时包装成适配器错误。
        """
        meta = meta or {}
        try:
            self._store.insert_memory(
                session_id=session_id,
                memory_type=MemoryType.SUMMARY.value,
                content=summary,
                keywords=[topic] if topic else [],
                salience=0.0,
                importance=SUMMARY_IMPORTANCE,
                confidence=1.0,
                source_turn_id=meta.get("turn_id"),
            )
        except Exception as exc:  # noqa: BLE001
            raise AdapterUnavailable(f"sqlite save_summary 失败：{exc}") from exc

    async def recall(self, session_id: str, query: str, limit: int) -> list[RecallItem]:
        """按会话取最近记忆并转成 RecallItem（打分留给 CTM）。

        Args:
            session_id: 会话键。
            query: 查询文本（SQLite 后端不参与打分，忽略）。
            limit: 上限。

        Returns:
            候选列表。

        Raises:
            AdapterUnavailable: 查询失败时包装成适配器错误。
        """
        try:
            rows = self._store.fetch_memories(
                session_id, list(_RECALL_TYPES), limit=max(1, int(limit))
            )
        except Exception as exc:  # noqa: BLE001
            raise AdapterUnavailable(f"sqlite recall 失败：{exc}") from exc
        items: list[RecallItem] = []
        for row in rows:
            try:
                memory_type = MemoryType(str(row.get("type") or "summary"))
            except ValueError:
                memory_type = MemoryType.SUMMARY
            items.append(
                RecallItem(
                    memory_id=int(row.get("id") or 0),
                    memory_type=memory_type,
                    content=str(row.get("content") or ""),
                    score=0.0,
                    relevance=0.0,
                    salience=float(row.get("emotional_salience") or 0.0),
                    recency=0.0,
                    usage=0.0,
                    reason="adapter",
                )
            )
        return items

    async def health(self) -> bool:
        """检查数据库可用；捕获所有异常返回 False。"""
        try:
            return bool(self._store.health().get("ok"))
        except Exception:  # noqa: BLE001
            return False
