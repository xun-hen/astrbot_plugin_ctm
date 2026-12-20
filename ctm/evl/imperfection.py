"""受控不完美器：仅在亲密、非严肃模式下极低概率加一个可识别的人类痕迹。

默认关闭；只允许预定义短语「（敲字）」，不引入乱码或新语义。
"""

from __future__ import annotations

import hashlib
import random

from .context import ExpressionContext

_ALLOWED_PHRASES = ("（敲字）",)
_SKIP_MODES = ("comfort", "serious")


class ImperfectionInjector:
    """默认关闭的受控不完美注入器。"""

    def __init__(
        self,
        enabled: bool = False,
        probability: float = 0.03,
        min_intimacy: float = 0.7,
    ) -> None:
        self.enabled = bool(enabled)
        try:
            self.probability = max(0.0, min(1.0, float(probability)))
        except (TypeError, ValueError):
            self.probability = 0.03
        try:
            self.min_intimacy = max(0.0, min(1.0, float(min_intimacy)))
        except (TypeError, ValueError):
            self.min_intimacy = 0.7

    def apply(
        self, text: str, ctx: ExpressionContext | None = None
    ) -> str:
        if not self.enabled or self.probability <= 0 or not text:
            return text
        mode = str(getattr(ctx, "personality_mode", "daily") or "daily")
        if mode in _SKIP_MODES:
            return text
        try:
            intimacy = float(getattr(ctx, "intimacy", 0.0) or 0.0)
        except (TypeError, ValueError):
            intimacy = 0.0
        if intimacy <= self.min_intimacy:
            return text
        if "```" in text or "http://" in text or "https://" in text:
            return text
        if text.endswith(_ALLOWED_PHRASES):
            return text
        seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
        rng = random.Random(seed)
        if rng.random() >= self.probability:
            return text
        phrase = _ALLOWED_PHRASES[rng.randrange(len(_ALLOWED_PHRASES))]
        return text.rstrip() + phrase
