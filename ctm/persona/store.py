"""人格状态持久化：plugin_meta 存状态，persona_changes 表存变更日志。"""

from __future__ import annotations

import time
from typing import Any

from ...config import PersonaConfig
from ..shared.types import EvolutionDecision, PersonaState
from .state import initial_state

META_PREFIX = "persona_state:"


def state_key(persona_key: str) -> str:
    return f"{META_PREFIX}{persona_key or 'default'}"


def load_state(store: Any, persona_key: str, cfg: PersonaConfig, now: float | None = None) -> PersonaState:
    key = str(persona_key or cfg.persona_key_default or "default")
    try:
        raw = store.get_meta(state_key(key), None)
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        return initial_state(key, cfg, float(now or time.time()))
    state = PersonaState.from_dict(raw)
    state.persona_key = key
    if not state.anchor:
        from .state import build_anchor

        state.anchor = build_anchor(cfg)
    if not state.L:
        state.L = dict(state.anchor)
    return state


def save_state(store: Any, state: PersonaState) -> None:
    try:
        store.set_meta(state_key(state.persona_key), state.to_dict())
    except Exception:  # noqa: BLE001
        pass


def append_changes(
    store: Any,
    decisions: list[EvolutionDecision],
    *,
    persona_key: str,
    timestamp: float,
    turn_source: str = "user_turn",
    source_diversity: Any = None,
) -> None:
    for decision in decisions:
        if not decision.applied or not decision.change_id:
            continue
        try:
            store.insert_persona_change(
                change_id=decision.change_id,
                persona_key=persona_key,
                timestamp=timestamp,
                layer=decision.layer,
                field=decision.field,
                old_value=decision.old_value,
                new_value=decision.new_value,
                evidence_ids=decision.evidence_ids,
                source_diversity=source_diversity,
                turn_source=turn_source,
                reason=decision.reason,
            )
        except Exception:  # noqa: BLE001
            continue
