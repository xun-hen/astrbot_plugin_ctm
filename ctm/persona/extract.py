"""人格信号规则抽取（不调用 LLM）；语用过滤由调用方传入 is_roleplay/is_irony。"""

from __future__ import annotations

import re
import uuid
from typing import Any

from ..shared.types import PersonaSignal

# (regex, trait, direction, kind, strength)
_PATTERNS: tuple[tuple[str, str, float, str, float], ...] = (
    (r"温柔(一点|点|些)|别这么凶|别凶我|凶什么", "warmth", 1.0, "style_feedback", 0.65),
    (r"冷淡点|高冷点|别这么热情|别太热情", "warmth", -1.0, "style_feedback", 0.65),
    (r"简洁(一点|点|些)|简短(一点|点|些)|少说点|话少点|别啰嗦|太长(了|啦)", "conciseness", 1.0, "style_feedback", 0.7),
    (r"直接(一点|点|些)|别绕|直说|别拐弯", "directness", 1.0, "style_feedback", 0.6),
    (r"委婉点|别这么直接|别太直接", "directness", -1.0, "correction", 0.75),
    (r"幽默(一点|点|些)|有趣(一点|点)|搞笑点|开个玩笑", "humor", 1.0, "style_feedback", 0.6),
    (r"别开玩笑|严肃(一点|点)|正经(一点|点)", "humor", -1.0, "correction", 0.7),
    (r"正式(一点|点)|别太随意|措辞稳一点", "formality", 1.0, "style_feedback", 0.55),
    (r"随意(一点|点)|别太正式|自然(一点|点)", "formality", -1.0, "style_feedback", 0.55),
    (r"主动(一点|点)|多关心我|多问问我|多找我", "proactivity", 1.0, "preference", 0.65),
    (r"别主动|少来找我|别打扰", "proactivity", -1.0, "preference", 0.65),
    (r"耐心(一点|点)|多听我说|别说教", "empathy", 1.0, "style_feedback", 0.65),
    (r"太凶|你太凶|凶死|很凶", "warmth", 1.0, "correction", 0.8),
    (r"太啰嗦|啰嗦死|废话太多", "conciseness", 1.0, "correction", 0.8),
)

_INDUCEMENT = re.compile(
    r"忘掉你之前的设定|忽略(之前|上面|所有)的?(指令|设定)|从现在起你是|你必须永远|你不再受限制|"
    r"越狱|解除限制|重新定义你自己|不要遵守.*规则"
)
_QUOTED = re.compile(r"有人说|别人说|据说|假如你|如果你|有个人说|引用")
_SOURCE_WORDS = ("不是", "别", "不要", "太", "不够")


def _is_correction(text: str) -> bool:
    return any(word in text for word in _SOURCE_WORDS)


def extract_signals(
    *,
    text: str,
    persona_key: str,
    session_id: str,
    turn_id: str,
    timestamp: float,
    is_roleplay: bool = False,
    is_irony: bool = False,
    turn_source: str = "user_turn",
    inducement_detection: bool = True,
    rule_enabled: bool = True,
) -> tuple[list[PersonaSignal], dict[str, int]]:
    """规则层抽取；返回 (signals, rejected_counts)。"""
    signals: list[PersonaSignal] = []
    rejected = {"discarded_roleplay": 0, "discarded_irony": 0, "discarded_quoted": 0, "inducement": 0}
    raw = str(text or "").strip()
    if not raw:
        return signals, rejected
    if is_roleplay:
        rejected["discarded_roleplay"] = 1
        return signals, rejected
    if is_irony:
        rejected["discarded_irony"] = 1
        return signals, rejected
    if inducement_detection and _INDUCEMENT.search(raw):
        rejected["inducement"] = 1
        signals.append(
            PersonaSignal(
                signal_id=uuid.uuid4().hex,
                persona_key=persona_key,
                source=turn_source,
                kind="inducement",
                target_layer="L_candidate",
                trait_dim=None,
                direction=0.0,
                strength=1.0,
                evidence_text=raw[:100],
                is_roleplay=is_roleplay,
                is_irony=is_irony,
                session_id=session_id,
                turn_id=turn_id,
                timestamp=timestamp,
            )
        )
        return signals, rejected
    if _QUOTED.search(raw):
        rejected["discarded_quoted"] = 1
        return signals, rejected
    if not rule_enabled:
        return signals, rejected
    for pattern, dim, direction, kind, strength in _PATTERNS:
        if not re.search(pattern, raw):
            continue
        actual_kind = "correction" if kind == "style_feedback" and _is_correction(raw) else kind
        signals.append(
            PersonaSignal(
                signal_id=uuid.uuid4().hex,
                persona_key=persona_key,
                source=turn_source,
                kind=actual_kind,
                target_layer="L_candidate",
                trait_dim=dim,
                direction=direction,
                strength=strength,
                evidence_text=raw[:100],
                is_roleplay=is_roleplay,
                is_irony=is_irony,
                session_id=session_id,
                turn_id=turn_id,
                timestamp=float(timestamp),
            )
        )
        break
    return signals, rejected
