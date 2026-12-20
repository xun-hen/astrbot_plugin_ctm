"""意图模型层：调用便宜模型（与话题判定并行）产出结构化意图。

失败降级：超时/异常/两次 JSON 解析失败 → 返回 None，由融合层回退规则。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Awaitable, Callable

from .schema import (
    ACT_CN,
    TARGET_CN,
    DialogueAct,
    EmotionState,
    EmotionTarget,
    IntentResult,
    RelationalIntent,
)

ProviderGetter = Callable[[str], Awaitable[Any]]

SYSTEM_PROMPT = """你是对话意图分析器。只输出一个 JSON 对象，不要 Markdown 代码块，不要解释。

对话行为枚举（可多选，至少一个）：
inform, request_action, request_info, reject, agree, confirm, clarify,
express_emotion, complain, probe, apologize, thank, suggest,
counter_question, irony, small_talk

关系意图枚举（可多选）：
seeking_validation, mild_pressure, giving_face, testing, distancing, bonding, boundary_setting

情感指向枚举：assistant / user_self / third_party / topic

输出格式：
{
  "dialogue_acts": ["..."],
  "implicature": "一句话，或 null",
  "emotion": {"valence": -1.0~1.0, "arousal": 0.0~1.0, "target": "..."},
  "relational_intent": ["..."],
  "response_hint": "1-2句建议，不超过60字",
  "confidence": 0.0~1.0
}

规则：
- 不确定时 confidence 给低值，不要硬猜。
- response_hint 用"建议/可能"，不用命令式。
- 反讽需结合上下文，不要仅凭单个词判断。
- 中文口语、反讽、玩笑与真不满、委婉请求要结合上下文区分。
"""

COMBINED_INTENT_APPENDIX = """

【附加任务：意图分析】
在同一个 JSON 对象里额外增加 "intent" 字段，值仍是对象：
{
  "dialogue_acts": ["..."],
  "implicature": "一句话或 null",
  "emotion": {"valence": -1.0~1.0, "arousal": 0.0~1.0, "target": "assistant|user_self|third_party|topic"},
  "relational_intent": ["..."],
  "response_hint": "1-2句建议，不超过60字",
  "confidence": 0.0~1.0
}
意图枚举与上面的对话行为/关系意图/情感指向一致。不确定时 confidence 给低值，不要硬猜。
"""

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S | re.I)


def build_user_prompt(
    message: str,
    *,
    recent: list[str] | None = None,
    last_assistant: str = "",
) -> str:
    """构造判定用 user prompt；只带最近几条用户消息和助手上一句。"""
    history = "\n".join(f"用户：{item}" for item in (recent or [])[-4:])
    lines = []
    if history:
        lines.append("最近对话：\n" + history)
    if last_assistant:
        lines.append("助手上一句：" + last_assistant[:160])
    lines.append("用户最新消息：" + (message or "")[:300])
    lines.append("请只输出 JSON。")
    return "\n\n".join(lines)


def parse_intent(text: Any) -> IntentResult | None:
    """解析模型输出；非法 JSON/字段返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    match = _FENCE_RE.search(raw)
    if match:
        raw = match.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    acts: list[DialogueAct] = []
    for value in data.get("dialogue_acts") or []:
        try:
            act = DialogueAct(str(value))
        except ValueError:
            continue
        if act not in acts:
            acts.append(act)
    if not acts:
        acts = [DialogueAct.UNKNOWN]
    relational: list[RelationalIntent] = []
    for value in data.get("relational_intent") or []:
        try:
            item = RelationalIntent(str(value))
        except ValueError:
            continue
        if item not in relational:
            relational.append(item)
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    emotion_raw = data.get("emotion") if isinstance(data.get("emotion"), dict) else {}
    try:
        valence = max(-1.0, min(1.0, float(emotion_raw.get("valence", 0.0))))
    except (TypeError, ValueError):
        valence = 0.0
    try:
        arousal = max(0.0, min(1.0, float(emotion_raw.get("arousal", 0.0))))
    except (TypeError, ValueError):
        arousal = 0.0
    try:
        target = EmotionTarget(str(emotion_raw.get("target") or "topic"))
    except ValueError:
        target = EmotionTarget.TOPIC
    implicature = data.get("implicature")
    return IntentResult(
        dialogue_acts=tuple(acts),
        emotion=EmotionState(valence, arousal, target),
        response_hint=str(data.get("response_hint") or "")[:60],
        implicature=str(implicature)[:80] if implicature else None,
        relational_intent=tuple(relational),
        confidence=confidence,
        source="llm",
    )


class IntentJudge:
    """意图模型调用门面（与话题判定并行使用）。"""

    def __init__(
        self,
        *,
        provider_getter: ProviderGetter,
        provider_id: str = "",
        timeout_seconds: float = 3.0,
    ) -> None:
        self._provider_getter = provider_getter
        self.provider_id = provider_id
        self.timeout_seconds = max(1.0, float(timeout_seconds or 3.0))

    async def judge(
        self,
        *,
        session_id: str,
        message: str,
        recent: list[str] | None = None,
        last_assistant: str = "",
    ) -> IntentResult | None:
        """调用模型；超时/异常/解析失败返回 None。"""
        if not str(message or "").strip():
            return None
        try:
            provider = await self._provider_getter(session_id)
        except Exception:  # noqa: BLE001
            provider = None
        if provider is None:
            return None
        prompt = build_user_prompt(
            message, recent=recent, last_assistant=last_assistant
        )
        for attempt in range(2):
            try:
                response = await asyncio.wait_for(
                    provider.text_chat(
                        system_prompt=SYSTEM_PROMPT,
                        contexts=[{"role": "user", "content": prompt}],
                        request_max_retries=1,
                    ),
                    timeout=self.timeout_seconds,
                )
            except Exception:  # noqa: BLE001 - 超时/模型失败直接降级
                return None
            result = parse_intent(getattr(response, "completion_text", "") or "")
            if result is not None:
                return result
            if attempt == 0:
                continue
        return None
