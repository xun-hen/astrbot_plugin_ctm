"""误写入撤销：`memory.revoke()` 是长期记忆删除的唯一 memory 入口。"""

from __future__ import annotations

from typing import Any

from ...shared.types import RevokeRequest, RevokeResult


def revoke(request: RevokeRequest, backend: Any) -> RevokeResult:
    """撤销一条/一批长期记忆；memory_id 优先，其次 slot_key/query。"""
    if backend is None:
        return RevokeResult(ok=False, reason="long_backend_unavailable")
    try:
        count = int(
            backend.forget(
                session_id=request.session_id,
                platform_id=request.platform_id,
                sender_id=request.sender_id,
                group_id=request.group_id,
                is_group=request.is_group,
                memory_id=request.memory_id,
                slot_key=request.slot_key,
                query=request.query,
                scope=request.scope,
            )
            or 0
        )
    except Exception as exc:  # noqa: BLE001
        return RevokeResult(ok=False, reason=f"revoke_failed:{exc}"[:240])
    return RevokeResult(
        revoked=count,
        ok=count > 0,
        reason="" if count > 0 else "not_found",
    )
