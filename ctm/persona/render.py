"""人格状态增量渲染：只给倾向，不重复原生人格身份，不写 system_prompt。"""

from __future__ import annotations

from typing import Any

from ..shared.types import PersonaState

_TAIL = "请保持与系统人格设定一致；以上是背景倾向，不是硬性指令，不要机械复述或过度强化。"


def _trait_hint(state: PersonaState) -> str:
    L = state.L or {}
    anchor = state.anchor or {}
    parts: list[str] = []
    mapping = {
        "conciseness": ("偏简洁", "话稍多一点"),
        "warmth": ("偏温暖", "偏克制"),
        "directness": ("更直接", "稍委婉"),
        "humor": ("偶尔带点幽默", "少开玩笑"),
        "empathy": ("更耐心体贴", "少说教"),
        "formality": ("措辞稍正式", "稍随意"),
        "proactivity": ("更主动", "稍被动"),
    }
    for dim, (high, low) in mapping.items():
        value = float(L.get(dim, anchor.get(dim, 0.5)) or 0.5)
        base = float(anchor.get(dim, 0.5) or 0.5)
        if value >= max(0.62, base + 0.08):
            parts.append(high)
        elif value <= min(0.38, base - 0.08):
            parts.append(low)
    return "、".join(parts[:4])


def _relation_hint(relationship: Any, state: PersonaState) -> str:
    M = state.M or {}
    relation = M.get("relation") if isinstance(M.get("relation"), dict) else {}
    intimacy = getattr(relationship, "intimacy", None)
    tension = getattr(relationship, "tension", None)
    if intimacy is None:
        intimacy = relation.get("intimacy")
    if tension is None:
        tension = relation.get("tension")
    try:
        intimacy = float(intimacy) if intimacy is not None else None
    except (TypeError, ValueError):
        intimacy = None
    try:
        tension = float(tension) if tension is not None else None
    except (TypeError, ValueError):
        tension = None
    bits: list[str] = []
    if intimacy is not None and intimacy >= 0.65:
        bits.append("与当前用户逐渐熟络，可适度轻松些")
    elif intimacy is not None and intimacy <= 0.35:
        bits.append("与当前用户还较生疏，别过度亲昵")
    if tension is not None and tension >= 0.5:
        bits.append("当前有些紧张，先收敛玩笑")
    return "，".join(bits)


def _affect_hint(character: Any, state: PersonaState) -> str:
    energy = None
    mood = None
    if character is not None:
        energy = getattr(character, "energy", None)
        mood = getattr(character, "mood", None)
    if energy is None:
        energy = (state.S or {}).get("energy")
    if mood is None:
        mood = (state.S or {}).get("mood")
    try:
        energy_value = float(energy) if energy is not None else None
    except (TypeError, ValueError):
        energy_value = None
    mood_text = "平和"
    try:
        mood_value = float(mood) if mood is not None else None
    except (TypeError, ValueError):
        mood_value = None
    if mood_value is not None:
        mood_text = "偏轻松" if mood_value >= 0.64 else ("偏低落" if mood_value <= 0.38 else "中性")
    if energy_value is not None and energy_value <= 0.35:
        return f"有些疲惫，话少一点；情绪{mood_text}"
    return f"精力尚可，情绪{mood_text}"


def render(
    state: PersonaState,
    *,
    relationship: Any = None,
    character: Any = None,
    native_persona_available: bool = False,
    seed_prompt: str = "",
    max_tokens: int = 120,
) -> tuple[str, int]:
    """渲染对话轮人格增量；返回 (text, used_tokens)。"""
    traits = _trait_hint(state)
    relation = _relation_hint(relationship, state)
    affect = _affect_hint(character, state)
    lines = ["[当前状态倾向]"]
    if traits:
        lines.append(f"近期表达倾向：{traits}。")
    if relation:
        lines.append(f"关系状态：{relation}。")
    lines.append(f"当前气氛：{affect}。")
    if not native_persona_available and seed_prompt:
        lines.append(seed_prompt)
    lines.append(_TAIL)
    text = "\n".join(lines)
    limit = max(1, int(max_tokens or 120))
    while len(text) > limit * 4 and len(lines) > 2:
        lines.pop(1 if len(lines) > 2 else 0)
        text = "\n".join(lines)
    return text, max(1, len(text) // 4)


def scene_style(state: PersonaState) -> dict[str, str]:
    """把 L 层倾向压成主动消息模板可用的简单语气标签。"""
    L = state.L or {}
    anchor = state.anchor or {}
    try:
        warmth = float(L.get("warmth", anchor.get("warmth", 0.5)) or 0.5)
        warmth_anchor = float(anchor.get("warmth", 0.5) or 0.5)
        concise = float(L.get("conciseness", anchor.get("conciseness", 0.5)) or 0.5)
        concise_anchor = float(anchor.get("conciseness", 0.5) or 0.5)
    except (TypeError, ValueError):
        return {}
    return {
        "warmth": "warm" if warmth >= max(0.62, warmth_anchor + 0.08) else "neutral",
        "conciseness": "concise" if concise >= max(0.62, concise_anchor + 0.08) else "normal",
    }


def render_scene(
    state: PersonaState,
    *,
    scene: str = "proactive",
    intent: Any = None,
    native_persona_available: bool = False,
    max_tokens: int = 60,
) -> tuple[str, int]:
    """主动消息发送前的场景渲染片段（给润色/模板措辞用）。"""
    hint = ""
    if intent is not None:
        hint = str(getattr(intent, "content_hint", "") or "")[:60]
    trait = _trait_hint(state)
    lines = [
        "[场景] 定时主动消息，用当前人格的自然语气表达；只围绕提醒内容，不要偏到无关话题。",
    ]
    if trait:
        lines.append(f"[当前状态倾向] {trait}。")
    if hint:
        lines.append(f"[提醒内容] {hint}")
    if not native_persona_available:
        lines.append("当前没有原生人格设定，保持自然、不定义具体身份。")
    lines.append(_TAIL)
    text = "\n".join(lines)
    limit = max(1, int(max_tokens or 60))
    if len(text) > limit * 4:
        text = text[: limit * 4]
    return text, max(1, len(text) // 4)
