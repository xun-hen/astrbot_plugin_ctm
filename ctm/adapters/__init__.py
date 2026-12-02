"""适配器工厂：按配置选择后端，失败回退 SQLite。

设计文档 §3.8 的选择逻辑：

| backend | 行为 |
| --- | --- |
| sqlite | 直接用本地库 |
| living_memory | 插件存在且健康 → 用；否则回退 SQLite 并记 WARN |
| memory_companion | 同上 |
| 非法值 | 回退 SQLite 并记 WARN |

工厂**永不抛异常**：任何时候都返回一个可用的 adapter。这样"换后端"最坏是
退化成本地库，而不是插件起不来。
"""

from __future__ import annotations

from typing import Any

from ...config import (
    BACKEND_LIVING_MEMORY,
    BACKEND_MEMORY_COMPANION,
    AdapterConfig,
)
from ..observability import LogCode, log_event
from .base import AdapterUnavailable, MemoryAdapter
from .living_memory_adapter import LivingMemoryAdapter
from .memory_companion_adapter import MemoryCompanionAdapter
from .sqlite_adapter import SQLiteAdapter

__all__ = [
    "AdapterUnavailable",
    "MemoryAdapter",
    "SQLiteAdapter",
    "LivingMemoryAdapter",
    "MemoryCompanionAdapter",
    "build_adapter",
    "create_adapter",
]


def build_adapter(cfg: AdapterConfig, store: Any, context: Any = None) -> MemoryAdapter:
    """按配置构造适配器（不探测健康，外部后端首次调用失败时再回退）。

    Args:
        cfg: 适配器配置。
        store: SQLite 持久层（回退用）。
        context: AstrBot Context（外部适配器需要）。

    Returns:
        构造好的适配器；sqlite 或未知 backend 返回 `SQLiteAdapter`。
    """
    if cfg.backend == BACKEND_LIVING_MEMORY:
        return LivingMemoryAdapter(context, store)
    if cfg.backend == BACKEND_MEMORY_COMPANION:
        return MemoryCompanionAdapter(context, store)
    return SQLiteAdapter(store)


async def create_adapter(
    cfg: AdapterConfig, store: Any, context: Any = None
) -> MemoryAdapter:
    """按配置创建适配器并探测健康；外部后端不可用时回退 SQLite。

    Args:
        cfg: 适配器配置。
        store: SQLite 持久层（回退用）。
        context: AstrBot Context（外部适配器需要）。

    Returns:
        可用的 MemoryAdapter。本函数不抛异常。
    """
    adapter = build_adapter(cfg, store, context)
    if isinstance(adapter, SQLiteAdapter):
        return adapter
    try:
        healthy = bool(await adapter.health())
    except Exception:  # noqa: BLE001 - 探测失败按不可用处理
        healthy = False
    if healthy:
        return adapter
    try:
        log_event(
            LogCode.ADAPTER_FALLBACK,
            backend=cfg.backend,
            reason="health_failed",
            fallback=cfg.fallback_sqlite,
        )
    except Exception:  # noqa: BLE001
        pass
    return SQLiteAdapter(store)
