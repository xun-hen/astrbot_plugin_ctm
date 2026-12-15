"""语气词注入器：按人格模式低概率在句尾加一个口语语气词。

边界：只在已有句子末尾、且原句以 。/！ 结尾时加一个词；不新增事实；
问句、代码、URL、Markdown 结构行不动；comfort/serious 模式禁用。
"""

from __future__ import annotations

import hashlib
import random

from .context import ExpressionContext

#: 各模式可用语气词；comfort/serious 不在表内（严格禁用）。
_PARTICLES: dict[str, tuple[str, ...]] = {
    "playful": ("呀", "啦", "嘛", "诶", "噢"),
    "daily": ("呀", "呢", "啦"),
}
_SKIP_LINE_PREFIXES = ("-", "*", "+", "#", ">", "|", " ", "```")


class Filler:
    """低概率语气词注入器。"""

    def __init__(self, enabled: bool = True, rate: float = 0.15) -> None:
        self.enabled = bool(enabled)
        try:
            self.rate = max(0.0, min(1.0, float(rate)))
        except (TypeError, ValueError):
            self.rate = 0.15

    def apply(
        self, text: str, ctx: ExpressionContext | None = None
    ) -> str:
        """返回可能在句尾加了一个语气词的文本；不满足条件原样返回。"""
        if not self.enabled or self.rate <= 0 or not text:
            return text
        mode = str(getattr(ctx, "personality_mode", "daily") or "daily")
        particles = _PARTICLES.get(mode)
        if not particles:
            return text
        if "```" in text or "http://" in text or "https://" in text:
            return text
        stripped = text.rstrip()
        if not stripped:
            return text
        # 问句不硬加语气词；其它句尾先去掉句读，直接贴在文本末尾。
        if stripped[-1] in "？?":
            return text
        body = stripped.rstrip("。！!，,；;")
        if not body or body[-1] in "呀啦嘛诶噢呢哈嗯":
            return text
        last_line = stripped.splitlines()[-1]
        if last_line.lstrip().startswith(_SKIP_LINE_PREFIXES):
            return text
        # 用内容 + 模式做确定性抽样：同一句重复处理结果稳定，也方便测试。
        seed = int(
            hashlib.sha256(f"{mode}|{stripped}".encode("utf-8")).hexdigest()[:8],
            16,
        )
        rng = random.Random(seed)
        if rng.random() >= self.rate:
            return text
        particle = particles[rng.randrange(len(particles))]
        return body + particle + text[len(stripped) :]
