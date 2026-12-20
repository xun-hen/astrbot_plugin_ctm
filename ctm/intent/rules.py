"""意图规则层：<5ms、零成本、高精度覆盖明确模式；命中才返回。

反例优先：``能不能别说了`` 不是请求行动，而是不满/拒绝，必须先匹配抱怨规则。
"""

from __future__ import annotations

import re

from .schema import (
    DialogueAct,
    EmotionState,
    EmotionTarget,
    IntentResult,
    RelationalIntent,
)

_COMPLAIN_RE = re.compile(
    r"你怎么又|说了多少遍|不是这个意思|你根本没|上次就|能不能别|可不可以别|别再说了|别说了"
)
_REJECT_RE = re.compile(r"不用了|算了|不需要|不必了|先不要")
_THANK_RE = re.compile(r"谢谢|多谢|感谢")
_APOLOGIZE_RE = re.compile(r"抱歉|对不起|不好意思")
_IRONY_RE = re.compile(r"真棒呢|行吧你厉害|真是天才")
_REQUEST_RE = re.compile(r"帮我|能不能|可不可以|麻烦你|你帮我|请你")

_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (_COMPLAIN_RE, "complain"),
    (_REJECT_RE, "reject"),
    (_THANK_RE, "thank"),
    (_APOLOGIZE_RE, "apologize"),
    (_IRONY_RE, "irony"),
    (_REQUEST_RE, "request_action"),
)


def analyze(text: str) -> IntentResult | None:
    """规则分析；没有命中返回 None（不注入，不硬猜）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    for pattern, kind in _RULES:
        if pattern.search(raw):
            return _build(kind, raw)
    return None


def _build(kind: str, text: str) -> IntentResult:
    if kind == "complain":
        return IntentResult(
            dialogue_acts=(DialogueAct.COMPLAIN,),
            emotion=EmotionState(-0.6, 0.6, EmotionTarget.ASSISTANT),
            response_hint="用户可能对助手不满：先回应情绪，别急着解释或堆细节。",
            implicature="可能觉得上次没有被认真对待",
            relational_intent=(RelationalIntent.MILD_PRESSURE,),
            confidence=0.85,
            source="rules",
        )
    if kind == "reject":
        return IntentResult(
            dialogue_acts=(DialogueAct.REJECT,),
            emotion=EmotionState(-0.1, 0.3, EmotionTarget.ASSISTANT),
            response_hint="用户在拒绝：确认一下，然后停止推进。",
            relational_intent=(RelationalIntent.BOUNDARY_SETTING,),
            confidence=0.9,
            source="rules",
        )
    if kind == "thank":
        return IntentResult(
            dialogue_acts=(DialogueAct.THANK,),
            emotion=EmotionState(0.6, 0.3, EmotionTarget.ASSISTANT),
            response_hint="用户在道谢：一句话回应即可。",
            confidence=0.95,
            source="rules",
        )
    if kind == "apologize":
        return IntentResult(
            dialogue_acts=(DialogueAct.APOLOGIZE,),
            emotion=EmotionState(0.1, 0.3, EmotionTarget.USER_SELF),
            response_hint="用户在道歉：简短接住，不用展开。",
            confidence=0.95,
            source="rules",
        )
    if kind == "irony":
        return IntentResult(
            dialogue_acts=(DialogueAct.IRONY,),
            emotion=EmotionState(-0.2, 0.4, EmotionTarget.ASSISTANT),
            response_hint="可能是反讽：轻松接住，不确定就确认。",
            implicature="可能是在说反话",
            confidence=0.7,
            source="rules",
        )
    return IntentResult(
        dialogue_acts=(DialogueAct.REQUEST_ACTION,),
        emotion=EmotionState(0.1, 0.3, EmotionTarget.ASSISTANT),
        response_hint="用户请你帮忙：直接给做法，一两句说清。",
        implicature="可能是委婉请求",
        confidence=0.9,
        source="rules",
    )
