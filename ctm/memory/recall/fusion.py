"""多路召回结果的确定性融合（去重 + 分数排序，不做 RRF/加权学习）。"""

from __future__ import annotations

from ...shared.types import ConflictFlag, RecallResponse


def fuse_responses(responses: list[RecallResponse]) -> RecallResponse:
    merged = RecallResponse(channel="fused")
    seen: set[tuple[str, str]] = set()
    flags: dict[tuple[str, str], ConflictFlag] = {}
    for response in responses:
        if response is None:
            continue
        merged.degraded = merged.degraded or response.degraded
        if response.degraded and not merged.degraded_reason:
            merged.degraded_reason = response.degraded_reason
            merged.degraded_strategy = response.degraded_strategy
        merged.budget_tokens += int(response.budget_tokens or 0)
        merged.consumed_tokens += int(response.consumed_tokens or 0)
        merged.dropped.extend(response.dropped)
        merged.diagnostics.setdefault(response.channel or "unknown", response.diagnostics)
        merged.agentic_rounds.extend(response.agentic_rounds)
        for candidate in response.candidates:
            key = (candidate.source, candidate.id)
            if key in seen:
                continue
            seen.add(key)
            merged.candidates.append(candidate)
        for flag in response.conflict_flags:
            key = (flag.kind, flag.reason, tuple(flag.candidate_ids))
            flags[key] = flag
    merged.candidates.sort(key=lambda c: c.score, reverse=True)
    merged.consumed_items = len(merged.candidates)
    merged.conflict_flags = list(flags.values())
    return merged
