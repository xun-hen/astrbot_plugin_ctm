"""memory 对外日志/诊断快照：只有纯数据，不读 core 运行态。"""

from __future__ import annotations

from ..shared.types import RecallResponse


def diag_for(response: RecallResponse) -> dict:
    """压缩成一个可 JSON 序列化的诊断条目。"""
    return {
        "channel": response.channel,
        "degraded": bool(response.degraded),
        "degraded_reason": response.degraded_reason,
        "degraded_strategy": response.degraded_strategy,
        "consumed_tokens": int(response.consumed_tokens or 0),
        "consumed_items": int(response.consumed_items or 0),
        "hits": int(response.hits or 0),
        "injected": int(response.injected or 0),
        "cut": int(response.cut or 0),
        "explored": bool(response.explored),
        "conflict_flags": [
            {
                "kind": flag.kind,
                "reason": flag.reason,
                "candidate_ids": list(flag.candidate_ids),
                "detail": flag.detail,
            }
            for flag in response.conflict_flags
        ],
        "agentic_rounds": list(response.agentic_rounds or []),
        "cursor": response.cursor,
        "next_cursor": response.next_cursor,
        "diagnostics": response.diagnostics,
    }


def merge_diag(existing: dict | None, channel: str, response: RecallResponse) -> dict:
    """把多阶段召回写进同一个 memory_diag；保留每路明细与累计值。"""
    merged = dict(existing) if isinstance(existing, dict) else {}
    channels = dict(merged.get("channels") or {})
    channels[channel] = diag_for(response)
    merged["channels"] = channels
    merged["degraded"] = any(
        bool(item.get("degraded")) for item in channels.values() if isinstance(item, dict)
    )
    merged["degraded_reasons"] = [
        f"{name}:{item.get('degraded_reason')}"
        for name, item in channels.items()
        if isinstance(item, dict) and item.get("degraded")
    ]
    conflicts: list = []
    seen: set[str] = set()
    for item in channels.values():
        if not isinstance(item, dict):
            continue
        for flag in item.get("conflict_flags") or []:
            key = repr(flag)
            if key not in seen:
                seen.add(key)
                conflicts.append(flag)
    merged["conflict_flags"] = conflicts
    merged["consumed_tokens"] = sum(
        int(item.get("consumed_tokens") or 0)
        for item in channels.values()
        if isinstance(item, dict)
    )
    merged["agentic_rounds"] = [
        round_info
        for item in channels.values()
        if isinstance(item, dict)
        for round_info in (item.get("agentic_rounds") or [])
    ]
    return merged
