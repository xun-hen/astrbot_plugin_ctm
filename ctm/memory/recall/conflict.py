"""召回冲突标记：只标记，不消解、不改写候选分数。

启发式保持保守：只有「文本明显重合」且「极性相反或数字不同」且「时间接近」才标记。
"""

from __future__ import annotations

import re
from typing import Any

from ...shared.types import ConflictFlag, RecallCandidate

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}|[\u4e00-\u9fff]+")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_NEG_CHARS = set("不没未别无莫勿非")
_NEAR_SECONDS = 7 * 86400.0


def _tokens(text: str) -> set[str]:
    raw = _WORD_RE.findall(str(text or ""))
    out: set[str] = set()
    for token in raw:
        if token.isascii():
            out.add(token.lower())
        else:
            # 中文 2-char 滑动窗口，降低分词依赖。
            out.update(token[i : i + 2] for i in range(max(1, len(token) - 1)))
    return {t for t in out if len(t) >= 2}


def _polarity(text: str) -> bool:
    return any(ch in _NEG_CHARS for ch in str(text or ""))


def _numbers(text: str) -> set[str]:
    return set(_NUM_RE.findall(str(text or "")))


def _timestamp(candidate: RecallCandidate) -> float:
    meta = candidate.metadata or {}
    for key in ("updated_at", "created_at", "at"):
        try:
            value = float(meta.get(key) or 0.0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0.0


def detect_conflicts(
    candidates: list[RecallCandidate],
) -> tuple[list[RecallCandidate], list[ConflictFlag]]:
    """返回 (带 conflict_flags 的候选, flags)。"""
    flags: list[ConflictFlag] = []
    for i in range(len(candidates)):
        a = candidates[i]
        ta = _tokens(a.content)
        if len(ta) < 2:
            continue
        ts_a = _timestamp(a)
        for j in range(i + 1, len(candidates)):
            b = candidates[j]
            tb = _tokens(b.content)
            if len(tb) < 2:
                continue
            ts_b = _timestamp(b)
            if ts_a and ts_b and abs(ts_a - ts_b) > _NEAR_SECONDS:
                continue
            shared = ta & tb
            union = ta | tb
            overlap = len(shared) / max(1, len(union))
            if overlap < 0.35 or len(shared) < 2:
                continue
            reason = ""
            kind = ""
            p_diff = _polarity(a.content) != _polarity(b.content)
            n_diff = bool(_numbers(a.content) and _numbers(b.content)) and (
                _numbers(a.content) != _numbers(b.content)
            )
            same_slot = bool(
                a.metadata.get("slot_key")
                and a.metadata.get("slot_key")
                == b.metadata.get("slot_key")
            )
            if p_diff and n_diff:
                kind, reason = "mixed", "时间接近且语义相反（极性与数值都不同）"
            elif p_diff:
                kind, reason = "polarity", "时间接近且语义相反（否定极性不同）"
            elif n_diff and same_slot:
                kind, reason = "numeric", "同槽位且数值不同"
            if not reason or kind not in {"polarity", "numeric", "mixed"}:
                continue
            flag = ConflictFlag(
                kind=kind,
                reason=reason,
                candidate_ids=[a.id, b.id],
                detail=f"{a.content[:60]} || {b.content[:60]}",
            )
            flags.append(flag)
            tag = f"conflict:{kind}"
            for candidate in (a, b):
                if tag not in candidate.conflict_flags:
                    candidate.conflict_flags.append(tag)
    return candidates, flags
