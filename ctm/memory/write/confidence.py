"""写入置信度策略：角色扮演/反讽不参与高置信记忆写入。"""

from __future__ import annotations


def blocked_reason(*, is_roleplay: bool = False, is_irony: bool = False) -> str:
    if is_roleplay:
        return "roleplay"
    if is_irony:
        return "irony"
    return ""


def effective_confidence(
    base: float, *, is_roleplay: bool = False, is_irony: bool = False
) -> float:
    """角色扮演/反讽内容压低置信度；正常内容保持原值。"""
    try:
        value = max(0.0, min(1.0, float(base)))
    except (TypeError, ValueError):
        value = 0.0
    if is_roleplay:
        return min(value, 0.2)
    if is_irony:
        return min(value, 0.35)
    return value
