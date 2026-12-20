"""意图驱动的人格路由：按文档规则建议模式，带最小驻留防抖。"""

from __future__ import annotations

from dataclasses import dataclass

from ..enums import PersonaMode

_MIN_RESIDENCE = 2


@dataclass(frozen=True)
class PersonaRoute:
    """一次路由结果。"""

    mode: PersonaMode
    changed: bool = False
    suggested: PersonaMode | None = None
    reason: str = ""


def suggest(intent: dict | None) -> tuple[PersonaMode | None, str]:
    """根据意图结果给出建议模式；无匹配返回 None（维持当前/回退基础选择）。"""
    if not isinstance(intent, dict):
        return None, ""
    acts = set(intent.get("dialogue_acts") or [])
    relation = set(intent.get("relational_intent") or [])
    emotion = intent.get("emotion") if isinstance(intent.get("emotion"), dict) else {}
    try:
        valence = float(emotion.get("valence", 0.0))
    except (TypeError, ValueError):
        valence = 0.0
    try:
        arousal = float(emotion.get("arousal", 0.0))
    except (TypeError, ValueError):
        arousal = 0.0
    target = str(emotion.get("target") or "")
    if (
        "express_emotion" in acts
        and valence < -0.2
        and target == "user_self"
    ):
        return PersonaMode.COMFORT, "express_emotion+negative+user_self"
    if (
        "complain" in acts
        and target == "assistant"
        and ("mild_pressure" in relation or "testing" in relation)
    ):
        return PersonaMode.SERIOUS, "complain+assistant+pressure"
    if (
        ("irony" in acts or "probe" in acts)
        and arousal < 0.6
        and target == "assistant"
    ):
        return PersonaMode.PLAYFUL, "irony/probe+low_arousal"
    if "request_action" in acts and "giving_face" in relation:
        return PersonaMode.DAILY, "request+giving_face"
    if "boundary_setting" in relation or "distancing" in relation:
        return PersonaMode.SERIOUS, "boundary/distancing"
    return None, ""


class PersonaRouter:
    """带最小驻留轮数的人格路由器（进程内状态）。"""

    def __init__(self, min_residence_turns: int = _MIN_RESIDENCE) -> None:
        self.min_residence_turns = max(1, int(min_residence_turns or 2))
        self._states: dict[str, dict] = {}

    def route(
        self,
        session_id: str,
        base: PersonaMode,
        intent: dict | None,
        *,
        shadow: bool = False,
    ) -> PersonaRoute:
        """返回本轮最终模式；shadow=True 只计算建议不实际切换。"""
        suggested, reason = suggest(intent)
        candidate = suggested or base
        state = self._states.get(session_id)
        if state is None:
            self._states[session_id] = {
                "mode": candidate.value,
                "turns": 1,
            }
            return PersonaRoute(
                mode=candidate, changed=False, suggested=suggested, reason=reason
            )
        current = PersonaMode(state["mode"])
        turns = int(state["turns"])
        changed = False
        if suggested is not None and shadow:
            chosen = current
        elif candidate == current:
            chosen = current
            turns += 1
        elif turns >= self.min_residence_turns:
            chosen = candidate
            turns = 1
            changed = True
        else:
            chosen = current
            turns += 1
        state["mode"] = chosen.value
        state["turns"] = turns
        self._states[session_id] = state
        # 只保留最近 500 个会话，避免无限增长。
        if len(self._states) > 500:
            for key in list(self._states)[: len(self._states) - 500]:
                self._states.pop(key, None)
        return PersonaRoute(
            mode=chosen, changed=changed, suggested=suggested, reason=reason
        )
