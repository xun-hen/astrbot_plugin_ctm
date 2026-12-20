"""EVL 主控：目前只挂 Fragmenter；后续变异器按同一接口追加。"""

from __future__ import annotations

from typing import Any

from ...config import EvlConfig
from .context import ExpressionContext
from .filler import Filler
from .fuzzer import Fuzzer
from .imperfection import ImperfectionInjector
from .fragmenter import Fragmenter
from .typing import TypingController


class ExpressionPipeline:
    """对 LLM 原始文本做后处理，不引入新语义。"""

    def __init__(self, cfg: EvlConfig) -> None:
        self.cfg = cfg
        self.fragmenter = Fragmenter(
            cfg.min_sentence_length, cfg.max_fragments
        )
        self.fuzzer = Fuzzer(
            getattr(cfg, "fuzzer_enabled", True),
            getattr(cfg, "fuzzer_probability", 0.35),
        )
        self.filler = Filler(
            getattr(cfg, "filler_enabled", True),
            getattr(cfg, "filler_rate", 0.15),
        )
        self.imperfection = ImperfectionInjector(
            getattr(cfg, "imperfection_enabled", False),
            getattr(cfg, "imperfection_probability", 0.03),
            getattr(cfg, "imperfection_min_intimacy", 0.7),
        )
        self.typing = TypingController(
            max_segments=getattr(cfg, "typing_max_segments", 3),
            min_chars=getattr(cfg, "typing_min_chars", 16),
            max_chars=getattr(cfg, "typing_max_chars", 40),
            delay_ms=getattr(cfg, "typing_delay_ms", 600),
        )

    def process_text(
        self, text: str, ctx: ExpressionContext | None = None
    ) -> str:
        """返回处理后的文本；关闭或异常时返回原文。"""
        if not text or not self.cfg.enabled:
            return text
        try:
            out = self.fuzzer.apply(text, ctx)
            out = self.fragmenter.apply(out, ctx)
            out = self.filler.apply(out, ctx)
            out = self.imperfection.apply(out, ctx)
            return out
        except Exception:  # noqa: BLE001 - EVL 失败绝不能影响回复
            return text

    def process(self, response: Any, ctx: ExpressionContext | None = None) -> Any:
        """直接处理 AstrBot 的 LLMResponse；修改 completion_text。"""
        try:
            raw = getattr(response, "completion_text", "") or ""
            if not raw:
                return response
            new_text = self.process_text(raw, ctx)
            if new_text and new_text != raw:
                response.completion_text = new_text
        except Exception:  # noqa: BLE001
            return response
        return response
