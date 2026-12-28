"""人格状态层：只通过本包的少量入口被 core/persona_caller 使用。"""

from __future__ import annotations

import time
from typing import Any

from ...config import PersonaConfig
from ..shared.types import EvolutionDecision, PersonaState
from . import extract as extract_mod
from . import log as log_mod
from . import render as render_mod
from . import store as store_mod
from .evolve import advance_context, transition

__all__ = ["render", "render_scene", "observe", "revoke", "snapshot"]


def render(state: PersonaState, **kwargs: Any) -> tuple[str, int]:
    return render_mod.render(state, **kwargs)


def render_scene(state: PersonaState, **kwargs: Any) -> tuple[str, int]:
    return render_mod.render_scene(state, **kwargs)


def observe(
    store: Any,
    persona_key: str,
    text: str,
    cfg: PersonaConfig,
    *,
    session_id: str = "",
    turn_id: str = "",
    now: float | None = None,
    is_roleplay: bool = False,
    is_irony: bool = False,
    turn_source: str = "user_turn",
    relationship: Any = None,
    character: Any = None,
) -> tuple[PersonaState, list[EvolutionDecision], dict[str, Any]]:
    """规则抽取 → L 准入演化 → 持久化 → 记变更日志；返回诊断。"""
    moment = float(now or time.time())
    state = store_mod.load_state(store, persona_key, cfg, moment)
    enabled_rule = bool(getattr(cfg, "rule_layer_enabled", True))
    signals, rejected = extract_mod.extract_signals(
        text=text,
        persona_key=str(persona_key or "default"),
        session_id=session_id,
        turn_id=turn_id,
        timestamp=moment,
        is_roleplay=is_roleplay,
        is_irony=is_irony,
        turn_source=turn_source,
        inducement_detection=bool(getattr(cfg, "inducement_detection", True)),
        rule_enabled=enabled_rule,
    )
    state = advance_context(
        state,
        cfg,
        now=moment,
        turn_source=turn_source,
        relationship=relationship,
        character=character,
    )
    new_state, decisions = transition(
        state,
        signals,
        cfg,
        now=moment,
        session_id=session_id,
        turn_source=turn_source,
    )
    store_mod.save_state(store, new_state)
    log_mod.log_turn(
        store,
        decisions,
        persona_key=str(persona_key or "default"),
        timestamp=moment,
        turn_source=turn_source,
    )
    diag = {
        "signals": len(signals),
        "rejected": rejected,
        "decisions": [
            {
                "applied": d.applied,
                "layer": d.layer,
                "field": d.field,
                "reason": d.reason,
                "change_id": d.change_id,
            }
            for d in decisions
        ],
        "turn_source": turn_source,
        "drift": log_mod.drift_score(new_state),
    }
    return new_state, decisions, diag


def observe_signals(
    store: Any,
    persona_key: str,
    signals: list[Any],
    cfg: PersonaConfig,
    *,
    session_id: str = "",
    turn_id: str = "",
    now: float | None = None,
    turn_source: str = "user_turn",
) -> tuple[PersonaState, list[EvolutionDecision], dict[str, Any]]:
    """用于异步 LLM 抽取结果：只合并信号并演化（不再跑规则抽取）。"""
    moment = float(now or time.time())
    state = store_mod.load_state(store, persona_key, cfg, moment)
    new_state, decisions = transition(
        state,
        signals,
        cfg,
        now=moment,
        session_id=session_id,
        turn_source=turn_source,
    )
    store_mod.save_state(store, new_state)
    log_mod.log_turn(
        store,
        decisions,
        persona_key=str(persona_key or "default"),
        timestamp=moment,
        turn_source=turn_source,
    )
    diag = {
        "signals": len(signals),
        "decisions": [
            {
                "applied": d.applied,
                "layer": d.layer,
                "field": d.field,
                "reason": d.reason,
                "change_id": d.change_id,
            }
            for d in decisions
        ],
        "turn_source": turn_source,
        "drift": log_mod.drift_score(new_state),
    }
    return new_state, decisions, diag


def revoke(
    store: Any,
    persona_key: str,
    change_id: str,
    cfg: PersonaConfig,
    *,
    now: float | None = None,
) -> bool:
    return log_mod.revert_change(
        store, persona_key, change_id, cfg, now=now
    )


def snapshot(
    store: Any, persona_key: str, cfg: PersonaConfig, *, now: float | None = None
) -> dict[str, Any]:
    state = store_mod.load_state(store, persona_key, cfg, now)
    return {
        "state": state.to_dict(),
        "drift": log_mod.drift_score(state),
        "diff": log_mod.diff_from_anchor(state),
    }
