"""长期记忆召回适配：把后端文本/统计包装成 RecallResponse。"""

from __future__ import annotations

from typing import Any

from ...shared.types import RecallCandidate, RecallResponse, RecallRequest


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


async def recall_longterm(request: RecallRequest, backend: Any) -> RecallResponse:
    """调用现有 LongTermMemory.recall；超时/异常返回 degraded 而非静默空。"""
    if backend is None:
        return RecallResponse(
            channel="longterm",
            degraded=True,
            degraded_reason="long_backend_unavailable",
            degraded_strategy="empty",
            budget_tokens=int(request.max_tokens or 0),
        )
    try:
        text = await backend.recall(
            session_id=request.session_id,
            platform_id=request.platform_id,
            sender_id=request.sender_id,
            group_id=request.group_id,
            is_group=request.is_group,
            query=request.query,
            max_tokens=request.max_tokens,
        )
    except Exception as exc:  # noqa: BLE001
        return RecallResponse(
            channel="longterm",
            degraded=True,
            degraded_reason=f"longterm:{exc}"[:240],
            degraded_strategy="empty",
            budget_tokens=int(request.max_tokens or 0),
        )
    detail = getattr(backend, "last_recall", None) or {}
    if not isinstance(detail, dict):
        detail = {}
    degraded = bool(detail.get("degraded"))
    rows = detail.get("rows") or []
    candidates: list[RecallCandidate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "")
        candidates.append(
            RecallCandidate(
                id=str(row.get("id") or ""),
                source="longterm",
                kind=kind,
                content=str(row.get("content") or ""),
                score=float(row.get("score") or 0.0),
                metadata={
                    "slot_key": str(row.get("slot_key") or ""),
                    "importance": float(row.get("importance") or 0.0),
                    "updated_at": float(row.get("updated_at") or 0.0),
                    "usage": int(row.get("use_count") or 0),
                    "scope": str(row.get("scope_type") or ""),
                },
            )
        )
    text = text or ""
    diagnostics = {
        k: v
        for k, v in detail.items()
        if k not in {"rows", "degraded", "reason", "strategy"}
    }
    diagnostics.update(
        {
            "hits": int(detail.get("hits") or 0),
            "injected": int(detail.get("injected") or 0),
            "cut": int(detail.get("cut") or 0),
            "explored": bool(detail.get("explored")),
            "scores": list(detail.get("scores") or []),
            "ids": list(detail.get("ids") or []),
            "usage": list(detail.get("usage") or []),
            "dropped": list(detail.get("dropped") or []),
        }
    )
    return RecallResponse(
        channel="longterm",
        candidates=candidates,
        text=text,
        consumed_tokens=_estimate_tokens(text),
        consumed_items=len(candidates),
        budget_tokens=int(request.max_tokens or 0),
        degraded=degraded,
        degraded_reason=str(detail.get("reason") or ""),
        degraded_strategy=str(detail.get("strategy") or ""),
        dropped=list(detail.get("dropped") or []),
        diagnostics=diagnostics,
        hits=int(detail.get("hits") or 0),
        injected=int(detail.get("injected") or 0),
        cut=int(detail.get("cut") or 0),
        explored=bool(detail.get("explored")),
        cursor=request.cursor,
    )
