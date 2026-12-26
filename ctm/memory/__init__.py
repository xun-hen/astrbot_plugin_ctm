"""记忆模块对外只有一个规则：core 只能看到 recall / write / revoke。

其他子模块（recall/*、write/*、store/*、logs.py）都是内部实现细节。
本包不 import `ctm.core`；人格/关系/预算全部从 `RecallRequest` 字段传入。
"""

from __future__ import annotations

from typing import Any

from ..shared.types import (
    RecallRequest,
    RecallResponse,
    RevokeRequest,
    RevokeResult,
    WriteEvent,
    WriteResult,
)
from .recall import recall as _recall
from .write import revoke as _revoke
from .write import write as _write

__all__ = ["recall", "write", "revoke"]


async def recall(
    request: RecallRequest,
    *,
    short_backend: Any = None,
    long_backend: Any = None,
) -> RecallResponse:
    """统一召回入口（短/长/融合）。失败返回 degraded，不抛到 hook。"""
    return await _recall(
        request,
        short_backend=short_backend,
        long_backend=long_backend,
    )


def write(event: WriteEvent, *, long_backend: Any = None) -> WriteResult:
    """写入长期记忆（异步抽取队列）。"""
    return _write(event, long_backend=long_backend)


def revoke(request: RevokeRequest, *, long_backend: Any = None) -> RevokeResult:
    """撤销长期记忆误写入。"""
    return _revoke(request, backend=long_backend)
