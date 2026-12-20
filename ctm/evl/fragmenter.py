"""聊天化分句器：正常聊天很少打标点。

规则（不改语义、只改标点/断行）：
* 句号 ``。`` 去掉，换成换行；长句在顶层逗号/分号/破折号处最多拆 ``max_fragments`` 段；
* 逗号/分号/顿号换成空格（长句中被拆开的位置换成换行）；
* 问号/叹号保留，由分段发送时作为切分点并去掉；
* 代码块、行内代码、URL、Markdown 结构行原样保留。
"""

from __future__ import annotations

import re
from typing import Any

from .context import ExpressionContext

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s<>()]+", re.I)
_SKIP_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s|#{1,6}\s|>\s|```|\||\d+\.\s)", re.M
)
_OPEN_BRACKETS = "（(「『【["
_CLOSE_BRACKETS = "）)」』】]"
_SPLIT_CHARS = "，,；;"
_CLAUSE_RE = re.compile(r"[，,；;、]")
_SENTENCE_MARK_RE = re.compile(r"[。！？!?]")


def _protect(text: str) -> tuple[str, list[str]]:
    """用占位符保护代码/URL，避免被改写。"""
    saved: list[str] = []

    def repl(match: re.Match[str]) -> str:
        saved.append(match.group(0))
        return f"\ue000{len(saved) - 1}\ue001"

    text = _CODE_FENCE_RE.sub(repl, text)
    text = _INLINE_CODE_RE.sub(repl, text)
    text = _URL_RE.sub(repl, text)
    return text, saved


def _restore(text: str, saved: list[str]) -> str:
    for index, original in enumerate(saved):
        text = text.replace(f"\ue000{index}\ue001", original)
    return text


class Fragmenter:
    """聊天化分句器。"""

    def __init__(
        self,
        min_sentence_length: int = 24,
        max_fragments: int = 3,
    ) -> None:
        self.min_sentence_length = max(8, int(min_sentence_length or 24))
        self.max_fragments = max(1, min(8, int(max_fragments or 3)))

    def apply(
        self, text: str, ctx: ExpressionContext | None = None
    ) -> str:
        """去掉句读并重排断行；没有可处理内容时原样返回。"""
        if not text:
            return text
        protected, saved = _protect(text)
        # 先按已有的换行拆行，代码/Markdown 行跳过；短行也去掉句号/逗号。
        out: list[str] = []
        for line in protected.split("\n"):
            if _SKIP_LINE_RE.match(line):
                out.append(line)
                continue
            out.append(self._process_line(line))
        result = "\n".join(part for part in out if part != "\x00")
        result = re.sub(r"[ \t]+\n", "\n", result)
        result = re.sub(r"\n{3,}", "\n\n", result).strip("\n")
        return _restore(result, saved)

    # ------------------------------------------------------------------ 内部
    def _process_line(self, line: str) -> str:
        # 句号换行：长文自然分段；再对每一句处理逗号。
        sentences = [s for s in _SENTENCE_MARK_RE.split(line) if s.strip()]
        if not sentences:
            return ""
        processed: list[str] = []
        for sentence in sentences:
            text = sentence.strip()
            if not text:
                continue
            if len(text) > self.min_sentence_length and self.max_fragments > 1:
                parts = self._split_long(text)
                processed.extend(parts)
            else:
                processed.append(_CLAUSE_RE.sub(" ", text).strip())
        return "\n".join(part for part in processed if part)

    def _split_long(self, text: str) -> list[str]:
        boundaries = self._split_points(text)
        parts: list[str] = []
        start = 0
        for position, width in boundaries[: self.max_fragments - 1]:
            piece = text[start:position].strip()
            if piece:
                parts.append(_CLAUSE_RE.sub(" ", piece).strip())
            start = position + width
        rest = text[start:].strip()
        if rest:
            parts.append(_CLAUSE_RE.sub(" ", rest).strip())
        if len(parts) <= 1:
            return [_CLAUSE_RE.sub(" ", text).strip()]
        return parts

    @staticmethod
    def _split_points(sentence: str) -> list[tuple[int, int]]:
        """找出顶层切分点 `(位置, 被替换字符数)`。"""
        points: list[tuple[int, int]] = []
        depth = 0
        in_cn_quote = False
        in_en_quote = False
        index = 0
        while index < len(sentence):
            char = sentence[index]
            if char in _OPEN_BRACKETS:
                depth += 1
            elif char in _CLOSE_BRACKETS:
                depth = max(0, depth - 1)
            elif char == "“":
                in_cn_quote = True
            elif char == "”":
                in_cn_quote = False
            elif char == '"':
                in_en_quote = not in_en_quote
            if depth == 0 and not in_cn_quote and not in_en_quote:
                if char in _SPLIT_CHARS:
                    points.append((index, 1))
                elif sentence.startswith("——", index):
                    points.append((index, 2))
                    index += 1
            index += 1
        return points


def fragment_text(
    text: str,
    *,
    min_sentence_length: int = 24,
    max_fragments: int = 3,
    ctx: Any = None,
) -> str:
    """便捷函数（测试/脚本用）。"""
    return Fragmenter(min_sentence_length, max_fragments).apply(text, ctx)
