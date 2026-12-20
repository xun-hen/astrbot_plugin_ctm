"""意图结果的数据结构、枚举与序列化。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DialogueAct(str, Enum):
    INFORM = "inform"
    REQUEST_ACTION = "request_action"
    REQUEST_INFO = "request_info"
    REJECT = "reject"
    AGREE = "agree"
    CONFIRM = "confirm"
    CLARIFY = "clarify"
    EXPRESS_EMOTION = "express_emotion"
    COMPLAIN = "complain"
    PROBE = "probe"
    APOLOGIZE = "apologize"
    THANK = "thank"
    SUGGEST = "suggest"
    COUNTER_QUESTION = "counter_question"
    IRONY = "irony"
    SMALL_TALK = "small_talk"
    UNKNOWN = "unknown"


class RelationalIntent(str, Enum):
    SEEKING_VALIDATION = "seeking_validation"
    MILD_PRESSURE = "mild_pressure"
    GIVING_FACE = "giving_face"
    TESTING = "testing"
    DISTANCING = "distancing"
    BONDING = "bonding"
    BOUNDARY_SETTING = "boundary_setting"


class EmotionTarget(str, Enum):
    ASSISTANT = "assistant"
    USER_SELF = "user_self"
    THIRD_PARTY = "third_party"
    TOPIC = "topic"


ACT_CN: dict[str, str] = {
    "inform": "告知",
    "request_action": "请求行动",
    "request_info": "询问信息",
    "reject": "拒绝",
    "agree": "同意",
    "confirm": "确认",
    "clarify": "澄清",
    "express_emotion": "表达情绪",
    "complain": "表达不满",
    "probe": "试探",
    "apologize": "道歉",
    "thank": "致谢",
    "suggest": "建议",
    "counter_question": "反问",
    "irony": "反讽",
    "small_talk": "闲聊",
    "unknown": "不明确",
}
TARGET_CN: dict[str, str] = {
    "assistant": "对助手",
    "user_self": "对自己",
    "third_party": "对第三方",
    "topic": "对话题",
}


@dataclass(frozen=True)
class EmotionState:
    """情感状态：valence [-1,1]、arousal [0,1]、target。"""

    valence: float = 0.0
    arousal: float = 0.0
    target: EmotionTarget = EmotionTarget.TOPIC

    def to_dict(self) -> dict[str, Any]:
        return {
            "valence": round(max(-1.0, min(1.0, float(self.valence))), 4),
            "arousal": round(max(0.0, min(1.0, float(self.arousal))), 4),
            "target": self.target.value,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "EmotionState":
        if not isinstance(data, dict):
            return cls()
        try:
            valence = max(-1.0, min(1.0, float(data.get("valence", 0.0))))
        except (TypeError, ValueError):
            valence = 0.0
        try:
            arousal = max(0.0, min(1.0, float(data.get("arousal", 0.0))))
        except (TypeError, ValueError):
            arousal = 0.0
        try:
            target = EmotionTarget(str(data.get("target") or "topic"))
        except ValueError:
            target = EmotionTarget.TOPIC
        return cls(valence=valence, arousal=arousal, target=target)


@dataclass(frozen=True)
class IntentResult:
    """一轮的意图分析结果。"""

    dialogue_acts: tuple[DialogueAct, ...] = (DialogueAct.UNKNOWN,)
    emotion: EmotionState = field(default_factory=EmotionState)
    response_hint: str = ""
    implicature: str | None = None
    relational_intent: tuple[RelationalIntent, ...] = ()
    confidence: float = 0.0
    source: str = "rules"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dialogue_acts": [act.value for act in self.dialogue_acts],
            "emotion": self.emotion.to_dict(),
            "response_hint": self.response_hint,
            "implicature": self.implicature,
            "relational_intent": [item.value for item in self.relational_intent],
            "confidence": round(
                max(0.0, min(1.0, float(self.confidence))), 4
            ),
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "IntentResult":
        if not isinstance(data, dict):
            return cls()
        acts: list[DialogueAct] = []
        for raw in data.get("dialogue_acts") or []:
            try:
                acts.append(DialogueAct(str(raw)))
            except ValueError:
                continue
        relational: list[RelationalIntent] = []
        for raw in data.get("relational_intent") or []:
            try:
                relational.append(RelationalIntent(str(raw)))
            except ValueError:
                continue
        try:
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
        except (TypeError, ValueError):
            confidence = 0.0
        return cls(
            dialogue_acts=tuple(acts) or (DialogueAct.UNKNOWN,),
            emotion=EmotionState.from_dict(data.get("emotion")),
            response_hint=str(data.get("response_hint") or ""),
            implicature=(
                str(data["implicature"])
                if data.get("implicature")
                else None
            ),
            relational_intent=tuple(relational),
            confidence=confidence,
            source=str(data.get("source") or "rules"),
        )
