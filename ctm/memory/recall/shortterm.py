"""短期记忆召回适配：统一请求/响应，不让调用方摸 MemoryStore 内部。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ...shared.types import RecallCandidate, RecallResponse, RecallRequest


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def recall_shortterm(request: RecallRequest, backend: Any) -> RecallResponse:
    """调用现有 MemoryStore 的短期召回；异常/后端失败变成 degraded。"""
    if backend is None:
        return RecallResponse(
            channel="shortterm",
            degraded=True,
            degraded_reason="short_backend_unavailable",
            degraded_strategy="empty",
            budget_tokens=int(request.max_tokens or 0),
        )
    try:
        # MemoryStore 内部吞异常；调用前重置 last_error，调用后读取。
        if hasattr(backend, "last_error"):
            backend.last_error = ""
        signal = SimpleNamespace(
            session_id=request.session_id,
            emotion_score=request.emotion_score,
            text=request.query,
        )
        state = SimpleNamespace(current_topic=request.topic_text)
        items = backend.recall_candidates(signal, state)
    except Exception as exc:  # noqa: BLE001
        return RecallResponse(
            channel="shortterm",
            degraded=True,
            degraded_reason=f"shortterm:{exc}"[:240],
            degraded_strategy="empty",
            budget_tokens=int(request.max_tokens or 0),
        )
    err = str(getattr(backend, "last_error", "") or "")
    candidates: list[RecallCandidate] = []
    for item in items or []:
        memory_type = getattr(item, "memory_type", "")
        type_value = getattr(memory_type, "value", str(memory_type))
        content = str(getattr(item, "content", "") or "")
        candidates.append(
            RecallCandidate(
                id=str(getattr(item, "memory_id", "")),
                source="shortterm",
                kind=type_value,
                content=content,
                score=float(getattr(item, "score", 0.0) or 0.0),
                metadata={
                    "memory_id": int(getattr(item, "memory_id", 0) or 0),
                    "memory_type": type_value,
                    "relevance": float(getattr(item, "relevance", 0.0) or 0.0),
                    "salience": float(getattr(item, "salience", 0.0) or 0.0),
                    "recency": float(getattr(item, "recency", 0.0) or 0.0),
                    "usage": float(getattr(item, "usage", 0.0) or 0.0),
                    "reason": str(getattr(item, "reason", "") or ""),
                    "created_at": float(getattr(item, "created_at", 0.0) or 0.0),
                },
            )
        )
    consumed = sum(_estimate_tokens(c.content) for c in candidates)
    return RecallResponse(
        channel="shortterm",
        candidates=candidates,
        consumed_tokens=consumed,
        consumed_items=len(candidates),
        budget_tokens=int(request.max_tokens or 0),
        degraded=bool(err),
        degraded_reason=(f"shortterm:{err}"[:240] if err else ""),
        degraded_strategy=("empty" if err else ""),
        diagnostics={"hits": len(candidates), "injected": len(candidates)},
    )
