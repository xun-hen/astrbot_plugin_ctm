"""分段发送控制器：把一段回复拆成 2–N 条短消息。

聊天化口径：去掉句末标点（。，；？！），按换行/句读切分后合并成不长的段。
只做切分和去尾标点，不新增、不改写实词；代码块原样返回。
"""

from __future__ import annotations

import re

_TRAILING = " \t\r\n。，,；;、？！!?…~"
_BOUNDARY_RE = re.compile(r"[\n。！？!?]+")


class TypingController:
    """把回复切成短段，避免一次发一大段。"""

    def __init__(
        self,
        *,
        max_segments: int = 3,
        min_chars: int = 16,
        max_chars: int = 40,
        delay_ms: int = 600,
    ) -> None:
        self.max_segments = max(1, min(8, int(max_segments or 3)))
        self.min_chars = max(4, int(min_chars or 16))
        self.max_chars = max(self.min_chars, int(max_chars or 40))
        self.delay_ms = max(0, int(delay_ms or 0))

    def split(self, text: str) -> list[str]:
        """按句读/换行切成不超过 ``max_segments`` 段；单段返回清理后的文本。"""
        raw = str(text or "").strip()
        if not raw or "```" in raw:
            return [raw] if raw else []
        pieces = [
            part.strip().strip(_TRAILING).strip()
            for part in _BOUNDARY_RE.split(raw)
        ]
        pieces = [part for part in pieces if part]
        if not pieces:
            return []
        # 长段按空格或硬上限切开，避免单条还是太长。
        expanded: list[str] = []
        for piece in pieces:
            while len(piece) > self.max_chars:
                cut = piece.rfind(" ", 0, self.max_chars + 1)
                if cut <= 0:
                    cut = self.max_chars
                head = piece[:cut].strip().strip(_TRAILING).strip()
                if head:
                    expanded.append(head)
                piece = piece[cut:].strip().strip(_TRAILING).strip()
            if piece:
                expanded.append(piece)
        if not expanded:
            return []
        if self.max_segments <= 1:
            return [" ".join(expanded)]
        chunks: list[str] = []
        buffer = ""
        for piece in expanded:
            candidate = self._join(buffer, piece)
            if not buffer:
                buffer = piece
            elif len(buffer) < self.min_chars and len(candidate) <= self.max_chars:
                buffer = candidate
            else:
                chunks.append(buffer)
                buffer = piece
        if buffer:
            chunks.append(buffer)
        chunks = [c.strip(_TRAILING).strip() for c in chunks if c.strip(_TRAILING).strip()]
        if len(chunks) > self.max_segments:
            head = chunks[: self.max_segments - 1]
            tail = chunks[self.max_segments - 1]
            for extra in chunks[self.max_segments :]:
                tail = self._join(tail, extra)
            return head + [tail]
        return chunks

    @staticmethod
    def _join(left: str, right: str) -> str:
        """中文之间直接拼接；英文/数字之间保留一个空格。"""
        if not left:
            return right
        if not right:
            return left
        if _is_cjk(left[-1]) or _is_cjk(right[0]):
            return left + right
        return left + " " + right


def _is_cjk(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff"
