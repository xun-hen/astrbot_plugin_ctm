"""人格 L 层状态：白名单特质、锚点与初始化（纯数据）。"""

from __future__ import annotations

from typing import Any

from ...config import PersonaConfig
from ..shared.types import PersonaState

TRAIT_SPACE: dict[str, tuple[float, float]] = {
    "directness": (0.0, 1.0),
    "formality": (0.0, 1.0),
    "humor": (0.0, 1.0),
    "proactivity": (0.0, 1.0),
    "empathy": (0.0, 1.0),
    "conciseness": (0.0, 1.0),
    "warmth": (0.0, 1.0),
}

TRAIT_LABELS = {
    "directness": "更直接",
    "formality": "更正式",
    "humor": "更幽默",
    "proactivity": "更主动",
    "empathy": "更耐心体贴",
    "conciseness": "更简洁",
    "warmth": "更温暖",
}


def clamp_trait(dim: str, value: float) -> float:
    low, high = TRAIT_SPACE.get(dim, (0.0, 1.0))
    return max(low, min(high, float(value)))


def build_anchor(cfg: PersonaConfig) -> dict[str, float]:
    """锚点 = 默认值 + 手动 native_anchor_hint；白名单外字段丢弃。"""
    default = float(getattr(cfg, "anchor_default_value", 0.5) or 0.5)
    anchor = {dim: default for dim in TRAIT_SPACE}
    hint = getattr(cfg, "native_anchor_hint", None) or {}
    if isinstance(hint, dict):
        for dim, value in hint.items():
            if dim not in TRAIT_SPACE:
                continue
            try:
                anchor[dim] = clamp_trait(dim, float(value))
            except (TypeError, ValueError):
                continue
    return anchor


def initial_state(persona_key: str, cfg: PersonaConfig, now: float = 0.0) -> PersonaState:
    anchor = build_anchor(cfg)
    return PersonaState(
        persona_key=str(persona_key or "default"),
        L=dict(anchor),
        M={"relation": {}, "topic_bias": {}},
        S={"energy": 0.7, "mood": "neutral"},
        anchor=anchor,
        updated_at=float(now),
        version=1,
    )


def validate_traits(traits: dict[str, Any]) -> dict[str, float]:
    """schema 层拒绝越界/不在白名单的字段。"""
    out: dict[str, float] = {}
    for dim, value in (traits or {}).items():
        if dim not in TRAIT_SPACE:
            raise ValueError(f"trait not in whitelist: {dim}")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid trait value for {dim}") from exc
        low, high = TRAIT_SPACE[dim]
        if numeric < low or numeric > high:
            raise ValueError(f"trait {dim} out of range")
        out[dim] = numeric
    return out
