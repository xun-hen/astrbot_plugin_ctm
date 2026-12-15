"""意图注入渲染：3–5 行、≤150 字，软约束语气。"""

from __future__ import annotations

from typing import Any

from .schema import ACT_CN, TARGET_CN, IntentResult

MAX_CHARS = 150
LOW_CONFIDENCE = 0.5


def render(intent: IntentResult | dict[str, Any] | None) -> str:
    """把意图结果渲染为注入块；低置信只给一行澄清建议。"""
    if intent is None:
        return ""
    result = intent if isinstance(intent, IntentResult) else IntentResult.from_dict(intent)
    if result.confidence < LOW_CONFIDENCE:
        return "[本轮意图分析]\n意图不明确，可先简短确认。"

    lines = ["[本轮意图分析]"]
    acts = [ACT_CN.get(act.value, act.value) for act in result.dialogue_acts]
    if acts:
        lines.append(f"对话行为：{' + '.join(acts)}")
    if result.implicature:
        lines.append(f"言外之意：{result.implicature}")
    if result.response_hint:
        lines.append(f"回应建议：{result.response_hint}")
    lines.append("语气：像朋友聊天，口语、简短；不列点、不总结，除非用户要求。")
    return "\n".join(lines)[:MAX_CHARS]
