"""L 层演化：四条件准入 + 纠偏权重 + 锚点/速率约束（纯函数，零 LLM）。"""

from __future__ import annotations

import uuid
from typing import Any

from ...config import PersonaConfig
from ..shared.types import EvolutionDecision, PersonaSignal, PersonaState
from .state import TRAIT_SPACE, clamp_trait

MAX_CANDIDATES = 300


def _num(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def advance_context(
    state: PersonaState,
    cfg: PersonaConfig,
    *,
    now: float,
    turn_source: str = "user_turn",
    relationship: Any = None,
    character: Any = None,
) -> PersonaState:
    """M/S 层的来源分流与独立衰减（L 由 transition 负责）。

    - user_turn：M 同步关系快照；S 向 character 当前值按 S_half_life_turns 衰减逼近。
    - proactive_followup：M 保持不变（不推进关系）；S 只以 0.3 权重、2 轮半衰期缓慢靠近。
    - system：不改 M/S。
    """
    if turn_source == "system":
        return state
    followup = turn_source == "proactive_followup"
    new = PersonaState.from_dict(state.to_dict())
    new.updated_at = float(now)

    M = dict(new.M or {})
    relation = dict(M.get("relation") or {})
    if not followup:
        if relationship is not None:
            for field in ("intimacy", "tension"):
                raw = getattr(relationship, field, None)
                if raw is not None:
                    relation[field] = max(0.0, min(1.0, _num(raw, 0.5)))
            if hasattr(relationship, "pending_promises"):
                promises = [
                    p for p in (getattr(relationship, "pending_promises", None) or [])
                    if isinstance(p, dict) and not p.get("done")
                ]
                M["topic_bias"] = {"pending_promises": len(promises)}
        else:
            step = max(0.0, min(0.1, _num(cfg.M_max_delta_per_turn, 0.1)))
            for field, target in (("intimacy", 0.5), ("tension", 0.0)):
                if field in relation:
                    diff = target - _num(relation[field], target)
                    relation[field] = max(0.0, min(1.0, _num(relation[field], target) + max(-step, min(step, diff)) * 0.25))
        M["relation"] = relation
    new.M = M

    S = dict(new.S or {})
    energy = _num(S.get("energy"), 0.7)
    mood = _num(S.get("mood"), 0.55)
    target_energy = _num(getattr(character, "energy", energy), energy) if character is not None else 0.7
    target_mood = _num(getattr(character, "mood", mood), mood) if character is not None else 0.55
    half_life = max(1, int(getattr(cfg, "proactive_followup_S_half_life_turns", 2) if followup else getattr(cfg, "S_half_life_turns", 4)))
    factor = 1.0 - 0.5 ** (1.0 / half_life)
    weight = _num(getattr(cfg, "proactive_followup_S_weight", 0.3), 0.3) if followup else 1.0
    energy = energy + (target_energy - energy) * factor * weight
    mood = mood + (target_mood - mood) * factor * weight
    S["energy"] = max(0.0, min(1.0, energy))
    S["mood"] = max(0.0, min(1.0, mood))
    S["turn_source"] = turn_source
    S["followup_decay"] = followup
    new.S = S
    return new


def transition(
    state: PersonaState,
    signals: list[PersonaSignal],
    cfg: PersonaConfig,
    *,
    now: float,
    session_id: str = "",
    turn_source: str = "user_turn",
) -> tuple[PersonaState, list[EvolutionDecision]]:
    new = PersonaState.from_dict(state.to_dict())
    decisions: list[EvolutionDecision] = []
    new.updated_at = float(now)
    new.turns_since_L = int(new.turns_since_L or 0) + 1
    if not new.anchor:
        from .state import build_anchor

        new.anchor = build_anchor(cfg)
        if not new.L:
            new.L = dict(new.anchor)

    for signal in signals:
        if signal.is_roleplay or signal.is_irony or signal.kind in {"inducement", "discarded_roleplay", "discarded_irony"}:
            decisions.append(
                EvolutionDecision(
                    applied=False,
                    layer="L",
                    field=signal.trait_dim or "",
                    reason=f"rejected_{signal.kind if signal.kind == 'inducement' else ('roleplay' if signal.is_roleplay else 'irony')}",
                    evidence_ids=[signal.signal_id],
                )
            )
            continue
        if signal.source == "proactive_followup" or turn_source == "proactive_followup":
            decisions.append(
                EvolutionDecision(
                    applied=False,
                    layer="L",
                    field=signal.trait_dim or "",
                    reason="rejected_followup_source",
                    evidence_ids=[signal.signal_id],
                )
            )
            continue
        if signal.target_layer != "L_candidate" or not signal.trait_dim:
            continue
        if signal.trait_dim not in TRAIT_SPACE:
            decisions.append(
                EvolutionDecision(
                    applied=False,
                    layer="L",
                    field=str(signal.trait_dim),
                    reason="unmapped_signal",
                    evidence_ids=[signal.signal_id],
                )
            )
            continue
        weight = float(signal.strength) * (
            float(cfg.correction_weight_multiplier)
            if signal.kind == "correction"
            else 1.0
        )
        new.candidates.append(
            {
                "signal_id": signal.signal_id,
                "trait_dim": signal.trait_dim,
                "direction": 1.0 if signal.direction >= 0 else -1.0,
                "weight": weight,
                "kind": signal.kind,
                "session_id": signal.session_id or session_id,
                "timestamp": float(signal.timestamp or now),
            }
        )
    if len(new.candidates) > MAX_CANDIDATES:
        new.candidates = new.candidates[-MAX_CANDIDATES:]

    dims: dict[str, list[dict[str, Any]]] = {}
    for item in new.candidates:
        dim = str(item.get("trait_dim") or "")
        if dim in TRAIT_SPACE:
            dims.setdefault(dim, []).append(item)

    for dim, items in dims.items():
        if not items:
            continue
        positive = [c for c in items if float(c.get("direction") or 0) > 0]
        negative = [c for c in items if float(c.get("direction") or 0) < 0]
        support = max(len(positive), len(negative))
        oppose = min(len(positive), len(negative))
        sources = {str(c.get("session_id") or "unknown") for c in items}
        timestamps = [float(c.get("timestamp") or now) for c in items]
        span_days = (max(timestamps) - min(timestamps)) / 86400.0 if timestamps else 0.0
        evidence = [str(c.get("signal_id") or "") for c in items]

        def reject(reason: str) -> None:
            decisions.append(
                EvolutionDecision(
                    applied=False,
                    layer="L",
                    field=dim,
                    reason=reason,
                    evidence_ids=evidence,
                )
            )

        if len(sources) < max(1, int(cfg.L_min_independent_sources)):
            reject("rejected_source_diversity")
            continue
        if len(sources) < max(1, int(cfg.L_min_session_spread)):
            reject("rejected_session_spread")
            continue
        if oppose > 0 and support < float(cfg.L_min_positive_ratio) * oppose:
            reject("rejected_positive_ratio")
            continue
        if oppose == 0 and support < 2:
            reject("rejected_support_count")
            continue
        if span_days < float(cfg.L_min_time_span_days):
            reject("rejected_time_span")
            continue
        if cfg.observe_only:
            reject("observe_only")
            continue
        if int(new.turns_since_L or 0) < int(cfg.L_rate_limit_turns):
            reject("rejected_rate_limit")
            continue
        if new.last_L_change_at and now - float(new.last_L_change_at) < float(cfg.L_cooldown_hours) * 3600.0:
            reject("rejected_cooldown")
            continue
        direction = 1.0 if len(positive) >= len(negative) else -1.0
        weight_total = sum(float(c.get("weight") or 0.0) for c in items)
        delta = direction * min(float(cfg.L_max_delta_per_change), max(0.01, weight_total * 0.02))
        old = float(new.L.get(dim, new.anchor.get(dim, cfg.anchor_default_value)))
        candidate = clamp_trait(dim, old + delta)
        anchor = float(new.anchor.get(dim, cfg.anchor_default_value))
        if abs(candidate - anchor) > float(cfg.anchor_max_drift_per_dim):
            reject("anchor_drift_exceeded")
            continue
        new.L[dim] = candidate
        new.last_L_change_at = float(now)
        new.turns_since_L = 0
        new.candidates = [c for c in new.candidates if c.get("trait_dim") != dim]
        new.version = int(new.version or 0) + 1
        decisions.append(
            EvolutionDecision(
                applied=True,
                layer="L",
                field=dim,
                old_value=old,
                new_value=candidate,
                reason="admitted",
                evidence_ids=evidence,
                change_id=uuid.uuid4().hex,
            )
        )
    return new, decisions
