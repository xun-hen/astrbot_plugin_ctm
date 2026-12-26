"""memory.write 入口：只在 core 触发，实际抽取/存储仍由后端负责。"""

from __future__ import annotations

from typing import Any

from ...shared.types import WriteEvent, WriteResult
from .extract import enqueue_extraction
from .revoke import revoke


def write(event: WriteEvent, *, long_backend: Any = None) -> WriteResult:
    """把一轮对话事件写入长期记忆（异步队列；立即返回排队结果）。"""
    return enqueue_extraction(event, long_backend)


__all__ = ["revoke", "write"]
