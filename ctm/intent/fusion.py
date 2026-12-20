"""规则 + 模型融合层。"""

from __future__ import annotations

from .schema import IntentResult


def fuse(
    rule: IntentResult | None, model: IntentResult | None
) -> IntentResult | None:
    """按文档规则融合规则与模型结果；两者都空返回 None。"""
    if rule is None and model is None:
        return None
    if rule is None:
        return model
    if model is None:
        return rule
    acts = list(rule.dialogue_acts)
    for act in model.dialogue_acts:
        if act not in acts:
            acts.append(act)
    relational = list(rule.relational_intent)
    for item in model.relational_intent:
        if item not in relational:
            relational.append(item)
    if model.response_hint:
        hint = model.response_hint
    else:
        hint = rule.response_hint
    return IntentResult(
        dialogue_acts=tuple(acts),
        emotion=model.emotion,
        response_hint=hint,
        implicature=model.implicature or rule.implicature,
        relational_intent=tuple(relational),
        confidence=max(rule.confidence, model.confidence),
        source="fusion",
    )
