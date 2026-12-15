"""意图推理模块：P1 先实现规则层与注入（模型层后续再接入）。"""

from .inject import render
from .rules import analyze
from .schema import (
    DialogueAct,
    EmotionState,
    EmotionTarget,
    IntentResult,
    RelationalIntent,
)

__all__ = [
    "DialogueAct",
    "EmotionState",
    "EmotionTarget",
    "IntentResult",
    "RelationalIntent",
    "analyze",
    "render",
]
