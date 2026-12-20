"""Fuzzer 精确度模糊器：把过精确的时间/数量改成口语化大概说法。

只做词面模糊（不改事实方向），概率触发；代码/行内代码/URL 不动。
"""

from __future__ import annotations

import hashlib
import random
import re

from .context import ExpressionContext

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s<>()]+", re.I)
_HOUR_MIN_RE = re.compile(r"(\d+)\s*小时\s*(\d+)\s*分")
_HALF_RE = re.compile(r"(\d+)\s*点半")
_MINUTE_RE = re.compile(r"(\d+)\s*分钟")


class Fuzzer:
    """时间/数量模糊器。"""

    def __init__(self, enabled: bool = True, probability: float = 0.35) -> None:
        self.enabled = bool(enabled)
        try:
            self.probability = max(0.0, min(1.0, float(probability)))
        except (TypeError, ValueError):
            self.probability = 0.35

    def apply(
        self, text: str, ctx: ExpressionContext | None = None
    ) -> str:
        if not self.enabled or self.probability <= 0 or not text:
            return text
        if "```" in text or "http://" in text or "https://" in text:
            # 代码/链接整体跳过，避免破坏命令和地址。
            return text
        seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
        rng = random.Random(seed)
        if rng.random() >= self.probability:
            return text

        def hour_min(match: re.Match[str]) -> str:
            hours = match.group(1)
            minutes = int(match.group(2))
            if minutes > 30:
                return f"{hours}个多小时"
            return f"快{hours}小时"

        def half(match: re.Match[str]) -> str:
            return rng.choice(("等会儿", "晚一点"))

        def minutes(match: re.Match[str]) -> str:
            return rng.choice(("一会儿", "一小会儿"))

        out = _HOUR_MIN_RE.sub(hour_min, text)
        out = _HALF_RE.sub(half, out)
        out = _MINUTE_RE.sub(minutes, out)
        return out
