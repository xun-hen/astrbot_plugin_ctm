"""分句器：把过长的句子在逗号/分号处拆成短句，不改语义。

规则：
* 只处理超过 ``min_sentence_length`` 的句子；
* 只在顶层（不在括号/引号内）的 ``,``/``，``/``;``/``；``/``——`` 处切分；
* 单句最多切成 ``max_fragments`` 段，其余内容留在最后一段；
* 切分处的逗号/分号替换为句号；不新增、不改写任何实词；
* 代码块、行内代码、URL 与 Markdown 结构行原样保留。
"""

from __future__ import annotations

import re
from typing import Any

from .context import ExpressionContext

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(r"https?://[^\s<>()]+", re.I)
_SENTENCE_RE = re.compile(r"[^。！？!?]+[。！？!?]*")
_SKIP_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s|#{1,6}\s|>\s|```|\||\d+\.\s)", re.M
)
_OPEN_BRACKETS = "（(「『【["
_CLOSE_BRACKETS = "）)」』】]"
_SPLIT_CHARS = "，,；;"


def _protect(text: str) -> tuple[str, list[str]]:
    """用占位符保护代码/URL，避免被分句器拆开。"""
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
    """句式碎化器。"""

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
        """对整段文本分句；没有可拆内容时原样返回。"""
        if not text or self.max_fragments <= 1:
            return text
        protected, saved = _protect(text)
        lines = protected.split("\n")
        processed: list[str] = []
        for line in lines:
            if _SKIP_LINE_RE.match(line):
                processed.append(line)
                continue
            processed.append(self._process_line(line))
        return _restore("\n".join(processed), saved)

    # ------------------------------------------------------------------ 内部
    def _process_line(self, line: str) -> str:
        if len(line.strip()) <= self.min_sentence_length:
            return line
        out: list[str] = []
        for match in _SENTENCE_RE.finditer(line):
            sentence = match.group(0)
            if len(sentence.strip()) > self.min_sentence_length:
                out.append(self._split_long(sentence))
            else:
                out.append(sentence)
        return "".join(out)

    def _split_long(self, sentence: str) -> str:
        boundaries = self._split_points(sentence)
        if not boundaries:
            return sentence
        parts: list[str] = []
        start = 0
        for position, width in boundaries[: self.max_fragments - 1]:
            piece = sentence[start:position].strip()
            if piece:
                parts.append(self._end_sentence(piece))
            start = position + width
        rest = sentence[start:].strip()
        if rest:
            parts.append(rest)
        if len(parts) <= 1:
            return sentence
        return "".join(parts)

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

    @staticmethod
    def _end_sentence(piece: str) -> str:
        if piece and piece[-1] in "。！？!?…":
            return piece
        return piece + "。"


def fragment_text(
    text: str,
    *,
    min_sentence_length: int = 24,
    max_fragments: int = 3,
    ctx: Any = None,
) -> str:
    """便捷函数（测试/脚本用）。"""
    return Fragmenter(min_sentence_length, max_fragments).apply(text, ctx)
