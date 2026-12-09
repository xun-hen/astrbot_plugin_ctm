"""表达编排钩子（M3）：把人格模式 + 角色状态翻译成「表达意图」。

设计边界（见 docs/ROADMAP.md §7）：

* **只输出意图，不渲染**：不内置 TTS / 表情包 / 分段发送；宿主插件可注册
  `on_ctm_expression(expression, decision)` 接管实际表达。
* **纯函数**：输入 persona 模式与角色状态，输出确定性字典，测试不需要 AstrBot。
* 关闭时（`expression.enabled=false`）调用方不产生该字段，`TurnDecision.expression`
  保持 `None`，`to_dict()` 里也不会出现。
"""

from __future__ import annotations

from typing import Any

from .enums import PersonaMode

#: 表情意图：空串表示"不表达表情"，由宿主决定用什么载体。
EMOJI_NONE = ""
EMOJI_WARM = "warm"
EMOJI_PLAYFUL = "playful"

#: 精力低于此值时建议分段（短句更省力）。
LOW_ENERGY = 0.4
#: 心情低于此值时建议软化语气。
LOW_MOOD = 0.4


def derive_expression(
    persona_mode: PersonaMode | str | None,
    character: Any | None = None,
) -> dict[str, Any]:
    """推导本轮的表达意图。

    Args:
        persona_mode: 本轮人格模式（`PersonaMode` 或它的 value）。
        character: 可选的 `CharacterState`（只读 `energy` / `mood`）。

    Returns:
        `{"segment": bool, "soften": bool, "emoji_intent": str, "reason": str}`。
    """
    try:
        mode = (
            persona_mode
            if isinstance(persona_mode, PersonaMode)
            else PersonaMode(str(persona_mode))
        )
    except (ValueError, TypeError):
        mode = PersonaMode.DAILY

    energy = _float_attr(character, "energy", 0.7)
    mood = _float_attr(character, "mood", 0.55)

    segment = False
    soften = False
    emoji_intent = EMOJI_NONE
    reasons: list[str] = [f"persona={mode.value}"]

    if mode == PersonaMode.COMFORT:
        soften = True
        segment = True
        emoji_intent = EMOJI_WARM
        reasons.append("comfort→软化/分段")
    elif mode == PersonaMode.PLAYFUL:
        emoji_intent = EMOJI_PLAYFUL
        reasons.append("playful→允许表情")
    elif mode == PersonaMode.SERIOUS:
        soften = False
        emoji_intent = EMOJI_NONE
        reasons.append("serious→收敛玩笑")

    if energy < LOW_ENERGY:
        segment = True
        reasons.append(f"energy={energy:.2f}<{LOW_ENERGY}→分段")
    if mood < LOW_MOOD:
        soften = True
        reasons.append(f"mood={mood:.2f}<{LOW_MOOD}→软化")

    return {
        "segment": bool(segment),
        "soften": bool(soften),
        "emoji_intent": emoji_intent,
        "reason": "；".join(reasons),
    }


def _float_attr(obj: Any, name: str, default: float) -> float:
    """安全读取数值属性；缺失/非法返回默认值。"""
    if obj is None:
        return default
    try:
        return float(getattr(obj, name, default))
    except (TypeError, ValueError):
        return default
