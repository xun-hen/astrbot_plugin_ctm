"""分段发送控制器：把一段回复按句子拆成 2–N 条消息，逐条发送。

只负责切分；真正的发送与延迟由插件在发送前钩子里完成。
不改变文本内容（仅去掉段首尾空白），不拆代码块。
"""

from __future__ import annotations

import re

_SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？!?])")


class TypingController:
    """把回复切成短段，避免一次发一大段。"""

    def __init__(
        self,
        *,
        max_segments: int = 3,
        min_chars: int = 16,
        delay_ms: int = 600,
    ) -> None:
        self.max_segments = max(1, min(8, int(max_segments or 3)))
        self.min_chars = max(4, int(min_chars or 16))
        self.delay_ms = max(0, int(delay_ms or 0))

    def split(self, text: str) -> list[str]:
        """按句号/问号/叹号切成不超过 ``max_segments`` 段；只有一段时返回原文。"""
        raw = str(text or "").strip()
        if not raw or self.max_segments <= 1 or "```" in raw:
            return [raw] if raw else []
        sentences = [part.strip() for part in _SENTENCE_BOUNDARY.split(raw) if part.strip()]
        if len(sentences) <= 1:
            return [raw]
        chunks: list[str] = []
        buffer = ""
        for sentence in sentences:
            buffer += sentence
            if len(buffer) >= self.min_chars:
                chunks.append(buffer)
                buffer = ""
        if buffer:
            chunks.append(buffer)
        if len(chunks) <= 1:
            return [raw]
        if len(chunks) > self.max_segments:
            head = chunks[: self.max_segments - 1]
            tail = "".join(chunks[self.max_segments - 1 :])
            return head + [tail]
        return chunks
