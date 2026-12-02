"""memory_companion 适配器（可选）。

memory_companion 通过事件/工具读写记忆包，接口与 LivingMemory 不同：
它更接近"注入包"而不是"长期存储"，因此这里只对接其公开的读写方法，
不复制它的内部表结构。

与 LivingMemory 相同的硬约束：不 import 对方、不假设对方已加载、
失败只抛 `AdapterUnavailable`。
"""

from __future__ import annotations

from typing import Any

from ..memory_store import RecallItem
from ._discovery import build_recall_items, call_first, find_star_plugin
from .base import AdapterUnavailable

PLUGIN_NAMES = ("astrbot_plugin_memory_companion", "memory_companion")
SAVE_METHODS = (
    "save_memory",
    "add_memory",
    "remember",
    "upsert_memory",
    "write_memory",
)
RECALL_METHODS = (
    "search_memory",
    "recall_memory",
    "query_memory",
    "get_relevant_memory",
    "recall",
)


class MemoryCompanionAdapter:
    """通过 memory_companion 的公开方法读写记忆。"""

    name = "memory_companion"

    def __init__(self, context: Any, store: Any = None) -> None:
        """初始化。

        Args:
            context: AstrBot `Context`。
            store: 回退用的 SQLite Store。
        """
        self._context = context
        self._store = store

    def _find_plugin(self) -> Any | None:
        """查找 memory_companion 插件实例；未安装返回 None。"""
        return find_star_plugin(self._context, PLUGIN_NAMES)

    async def save_summary(
        self,
        session_id: str,
        topic: str,
        summary: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """把摘要写入对方的记忆包。

        Raises:
            AdapterUnavailable: 插件缺失或调用失败。
        """
        target = self._find_plugin()
        if target is None:
            raise AdapterUnavailable("memory_companion 插件未加载")
        text = f"{topic}：{summary}" if topic else summary
        await call_first(target, SAVE_METHODS, text)

    async def recall(self, session_id: str, query: str, limit: int) -> list[RecallItem]:
        """从对方记忆包召回。

        Raises:
            AdapterUnavailable: 插件缺失或调用失败。
        """
        target = self._find_plugin()
        if target is None:
            raise AdapterUnavailable("memory_companion 插件未加载")
        raw = None
        for args, kwargs in (
            ((query,), {"limit": limit}),
            ((query, limit), {}),
            ((query,), {}),
        ):
            try:
                raw = await call_first(target, RECALL_METHODS, *args, **kwargs)
                break
            except AdapterUnavailable:
                continue
        if raw is None:
            raise AdapterUnavailable("memory_companion 召回方法不可用")
        return build_recall_items(raw, limit)

    async def health(self) -> bool:
        """探活：插件存在且读写方法可调用返回 True。"""
        try:
            target = self._find_plugin()
            if target is None:
                return False
            return any(
                callable(getattr(target, name, None))
                for name in (*SAVE_METHODS, *RECALL_METHODS)
            )
        except Exception:  # noqa: BLE001
            return False
