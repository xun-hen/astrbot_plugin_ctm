"""人格变更日志的回滚、差异与漂移计算。"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from ...config import PersonaConfig
from ..shared.types import EvolutionDecision, PersonaState
from .state import TRAIT_SPACE, clamp_trait
from .store import load_state, save_state


def drift_score(state: PersonaState) -> float:
    return round(
        sum(
            abs(float(state.L.get(dim, state.anchor.get(dim, 0.5)))
                - float(state.anchor.get(dim, 0.5)))
            for dim in TRAIT_SPACE
        ),
        4,
    )


def diff_from_anchor(state: PersonaState) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for dim in TRAIT_SPACE:
        value = round(float(state.L.get(dim, 0.5)), 4)
        anchor = round(float(state.anchor.get(dim, 0.5)), 4)
        if abs(value - anchor) > 1e-6:
            out[dim] = {"value": value, "anchor": anchor, "delta": round(value - anchor, 4)}
    return out


def revert_change(
    store: Any,
    persona_key: str,
    change_id: str,
    cfg: PersonaConfig,
    *,
    now: float | None = None,
) -> bool:
    """把一条已应用的 L 变更恢复为 old_value，并记一条回滚日志。"""
    row = store.get_persona_change(change_id)
    if not row or str(row.get("persona_key")) != str(persona_key):
        return False
    if str(row.get("layer")) != "L":
        return False
    field = str(row.get("field") or "")
    if field not in TRAIT_SPACE:
        return False
    try:
        old_value = float(json.loads(row.get("new_value") or "null"))
        target_value = float(json.loads(row.get("old_value") or "null"))
    except (TypeError, ValueError):
        return False
    state = load_state(store, persona_key, cfg, now)
    current = float(state.L.get(field, target_value))
    state.L[field] = clamp_trait(field, target_value)
    state.version = int(state.version or 0) + 1
    state.updated_at = float(now or time.time())
    save_state(store, state)
    try:
        store.insert_persona_change(
            change_id=uuid.uuid4().hex,
            persona_key=str(persona_key),
            timestamp=float(now or time.time()),
            layer="L",
            field=field,
            old_value=current,
            new_value=state.L[field],
            evidence_ids=[],
            source_diversity=None,
            turn_source="revert",
            reason=f"revert:{change_id}",
        )
    except Exception:  # noqa: BLE001
        pass
    return True


def log_turn(
    store: Any,
    decisions: list[EvolutionDecision],
    *,
    persona_key: str,
    timestamp: float,
    turn_source: str,
) -> None:
    from .store import append_changes

    append_changes(
        store,
        decisions,
        persona_key=persona_key,
        timestamp=timestamp,
        turn_source=turn_source,
    )
