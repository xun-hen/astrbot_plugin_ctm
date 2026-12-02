"""LivingMemory 适配器（可选）。

对接 astrbot_plugin_living_memory 的长期记忆接口。本适配器的一切都建立在
"插件存在且暴露了预期方法"之上；不存在就抛 `AdapterUnavailable`，
由工厂回退 SQLite——**不允许 import 期依赖对方插件**。

数据边界：只发送摘要文本与最小元数据（session_id / 时间），不发送原始聊天记录。
"""

from __future__ import annotations

from typing import Any

from ..memory_store import RecallItem
from ._discovery import build_recall_items, call_first, find_star_plugin
from .base import AdapterUnavailable

PLUGIN_NAMES = ("astrbot_plugin_living_memory", "living_memory")
SAVE_METHODS = (
    "memorize_long_term_memory",
    "save_long_term_memory",
    "save_memory",
    "add_memory",
    "remember",
)
RECALL_METHODS = (
    "recall_long_term_memory",
    "search_long_term_memory",
    "search_memory",
    "recall",
    "query_memory",
)


class LivingMemoryAdapter:
    """通过 LivingMemory 的公开方法读写长期记忆。"""

    name = "living_memory"

    def __init__(self, context: Any, store: Any = None) -> None:
        """初始化。

        Args:
            context: AstrBot `Context`，用于查找目标插件与调用方法。
            store: 回退用的 SQLite Store（工厂在回退时使用）。
        """
        self._context = context
        self._store = store

    def _find_plugin(self) -> Any | None:
        """查找 LivingMemory 插件实例；未安装返回 None，不抛异常。"""
        return find_star_plugin(self._context, PLUGIN_NAMES)

    async def save_summary(
        self,
        session_id: str,
        topic: str,
        summary: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """调用对方写入方法保存摘要。

        Raises:
            AdapterUnavailable: 插件缺失或调用失败。
        """
        target = self._find_plugin()
        if target is None:
            raise AdapterUnavailable("living_memory 插件未加载")
        text = f"{topic}：{summary}" if topic else summary
        await call_first(target, SAVE_METHODS, text)

    async def recall(self, session_id: str, query: str, limit: int) -> list[RecallItem]:
        """调用对方召回方法取候选（score 置 0，由 CTM 重排）。

        Raises:
            AdapterUnavailable: 插件缺失或调用失败。
        """
        target = self._find_plugin()
        if target is None:
            raise AdapterUnavailable("living_memory 插件未加载")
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
            raise AdapterUnavailable("living_memory 召回方法不可用")
        return build_recall_items(raw, limit)

    async def health(self) -> bool:
        """探活：插件存在且召回方法可调用返回 True；捕获所有异常。"""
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
