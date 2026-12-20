"""EVL 聊天化分句 / 语气词 / 分段发送单测。"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import EvlConfig, load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.evl import ExpressionPipeline  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.context import ExpressionContext  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.filler import Filler  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.fuzzer import Fuzzer  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.imperfection import ImperfectionInjector  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.fragmenter import Fragmenter, fragment_text  # noqa: E402
from astrbot_plugin_ctm.ctm.evl.typing import TypingController  # noqa: E402


def semantic_chars(text: str) -> str:
    """去掉标点/空白后的字符序列，用于断言不新增/不改写实词。"""
    return re.sub(r"[\s，。,.!?！？、；;：:\"'“”‘’（）()【】\[\]…~—\-]+", "", text)


class FragmenterTest(unittest.TestCase):
    def test_short_sentence_loses_period(self) -> None:
        text = "今天先到这里吧。"
        out = Fragmenter(24, 3).apply(text)
        self.assertEqual(out, "今天先到这里吧")
        self.assertNotIn("。", out)

    def test_long_sentence_split_without_periods(self) -> None:
        text = "我今天其实挺累的，但是还是想把这件事做完，然后再去休息。"
        out = fragment_text(text, min_sentence_length=24, max_fragments=3)
        self.assertNotIn("。", out)
        self.assertNotIn("，", out)
        self.assertIn("\n", out)
        self.assertEqual(semantic_chars(out), semantic_chars(text))
        self.assertTrue(out.startswith("我今天其实挺累的"))

    def test_question_and_exclamation_removed(self) -> None:
        text = "你还好吗？我有点担心！"
        out = Fragmenter(24, 3).apply(text)
        self.assertEqual(out, "你还好吗\n我有点担心")

    def test_max_fragments_limits_lines(self) -> None:
        text = "第一段内容比较长，第二段内容也比较长，第三段内容同样很长，第四段还在这里。"
        out = fragment_text(text, min_sentence_length=10, max_fragments=2)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertNotIn("，", out)

    def test_punctuation_only_change(self) -> None:
        text = "今天天气不错，适合出去走走，不过下午可能会下雨，记得带伞。"
        out = fragment_text(text, min_sentence_length=10, max_fragments=3)
        self.assertNotEqual(out, text)
        self.assertEqual(semantic_chars(out), semantic_chars(text))

    def test_code_url_and_markdown_untouched(self) -> None:
        code = "```python\nprint('a，b，c')\n```"
        self.assertEqual(Fragmenter(8, 3).apply(code), code)
        url = "请看 https://example.com/a,b,c 这个地址，里面有说明，还有示例。"
        out = Fragmenter(8, 2).apply(url)
        self.assertIn("https://example.com/a,b,c", out)
        bullet = "- 第一点内容比较长，第二点内容也比较长，第三点内容同样很长"
        self.assertEqual(Fragmenter(8, 3).apply(bullet), bullet)

    def test_quotes_content_preserved(self) -> None:
        text = "他说“我知道，但是不行”，然后就走了，我们继续聊了很久很久很久很久。"
        out = Fragmenter(8, 3).apply(text)
        self.assertEqual(semantic_chars(out), semantic_chars(text))

    def test_max_fragments_one_still_cleans(self) -> None:
        text = "这是一句很长的话，有逗号，也有分号；还有更多内容，不应该被拆分。"
        out = Fragmenter(8, 1).apply(text)
        self.assertNotIn("，", out)
        self.assertNotIn("。", out)
        self.assertEqual(len(out.splitlines()), 1)


class FuzzerTest(unittest.TestCase):
    def test_vague_time_and_quantity(self) -> None:
        out = Fuzzer(True, 1.0).apply("睡了6小时41分，再等5分钟")
        self.assertIn("6个多小时", out)
        self.assertTrue("一会儿" in out or "一小会儿" in out)
        self.assertNotIn("6小时41分", out)

    def test_half_hour_and_rate_zero(self) -> None:
        text = "我3点半到"
        self.assertIn(
            Fuzzer(True, 1.0).apply(text), ("我等会儿到", "我晚一点到")
        )
        self.assertEqual(Fuzzer(True, 0.0).apply(text), text)

    def test_code_untouched(self) -> None:
        text = "```\nsleep 5分钟\n```"
        self.assertEqual(Fuzzer(True, 1.0).apply(text), text)


class ImperfectionTest(unittest.TestCase):
    def test_default_off(self) -> None:
        ctx = ExpressionContext(personality_mode="daily", intimacy=0.9)
        self.assertEqual(ImperfectionInjector().apply("在吗", ctx), "在吗")

    def test_enabled_high_intimacy(self) -> None:
        ctx = ExpressionContext(personality_mode="daily", intimacy=0.9)
        out = ImperfectionInjector(True, 1.0, 0.7).apply("在吗", ctx)
        self.assertTrue(out.endswith("（敲字）"))

    def test_mode_and_intimacy_gates(self) -> None:
        for mode in ("comfort", "serious"):
            ctx = ExpressionContext(personality_mode=mode, intimacy=0.9)
            self.assertEqual(
                ImperfectionInjector(True, 1.0, 0.7).apply("在吗", ctx), "在吗"
            )
        ctx = ExpressionContext(personality_mode="daily", intimacy=0.3)
        self.assertEqual(
            ImperfectionInjector(True, 1.0, 0.7).apply("在吗", ctx), "在吗"
        )


class FillerTest(unittest.TestCase):
    def test_rate_one_adds_particle_without_period(self) -> None:
        out = Filler(True, 1.0).apply(
            "今天先到这里", ExpressionContext(personality_mode="daily")
        )
        self.assertTrue(out.startswith("今天先到这里"))
        self.assertIn(out[-1], "呀呢啦")
        self.assertNotIn("。", out)

    def test_period_is_dropped_before_particle(self) -> None:
        out = Filler(True, 1.0).apply(
            "今天先到这里。", ExpressionContext(personality_mode="daily")
        )
        self.assertTrue(out.startswith("今天先到这里"))
        self.assertNotIn("。", out)

    def test_serious_and_comfort_disabled(self) -> None:
        for mode in ("serious", "comfort"):
            text = "今天先到这里。"
            out = Filler(True, 1.0).apply(text, ExpressionContext(personality_mode=mode))
            self.assertEqual(out, text)

    def test_question_and_code_untouched(self) -> None:
        self.assertEqual(
            Filler(True, 1.0).apply("你还好吗？", ExpressionContext(personality_mode="daily")),
            "你还好吗？",
        )
        code = "```\nprint('x')\n```"
        self.assertEqual(Filler(True, 1.0).apply(code), code)

    def test_deterministic(self) -> None:
        text = "今天先到这里"
        a = Filler(True, 1.0).apply(text, ExpressionContext(personality_mode="playful"))
        b = Filler(True, 1.0).apply(text, ExpressionContext(personality_mode="playful"))
        self.assertEqual(a, b)


class TypingTest(unittest.TestCase):
    def test_splits_sentences_without_punctuation(self) -> None:
        text = "第一句很长很长很长很长\n第二句也很长很长很长很长\n第三句同样很长很长很长很长"
        segments = TypingController(
            max_segments=3, min_chars=16, max_chars=40, delay_ms=0
        ).split(text)
        self.assertGreaterEqual(len(segments), 2)
        self.assertLessEqual(len(segments), 3)
        for segment in segments:
            self.assertFalse(segment.endswith(("。", "，", "？", "！")))
        self.assertEqual(semantic_chars("".join(segments)), semantic_chars(text))

    def test_short_text_kept_single_without_period(self) -> None:
        self.assertEqual(TypingController().split("好的。"), ["好的"])

    def test_max_segments_limits(self) -> None:
        text = "\n".join(f"第{i}句话非常非常长非常非常长" for i in range(1, 7))
        segments = TypingController(
            max_segments=2, min_chars=8, max_chars=80, delay_ms=0
        ).split(text)
        self.assertEqual(len(segments), 2)
        self.assertEqual(semantic_chars("".join(segments)), semantic_chars(text))

    def test_max_chars_hard_split(self) -> None:
        text = "一" * 100
        segments = TypingController(
            max_segments=5, min_chars=8, max_chars=30, delay_ms=0
        ).split(text)
        self.assertGreaterEqual(len(segments), 4)
        self.assertTrue(all(len(segment) <= 30 for segment in segments))

    def test_code_fence_not_split(self) -> None:
        text = "```\n第一句。第二句。\n```"
        self.assertEqual(TypingController().split(text), [text])


class PipelineTest(unittest.TestCase):
    def test_disabled_returns_raw(self) -> None:
        cfg = EvlConfig(enabled=False)
        pipeline = ExpressionPipeline(cfg)
        text = "我今天其实挺累的，但是还是想把这件事做完，然后再去休息。"
        self.assertEqual(pipeline.process_text(text), text)

    def test_enabled_chat_style(self) -> None:
        pipeline = ExpressionPipeline(EvlConfig(enabled=True, filler_enabled=False))
        text = "我今天其实挺累的，但是还是想把这件事做完，然后再去休息。"
        out = pipeline.process_text(text)
        self.assertNotEqual(out, text)
        self.assertNotIn("。", out)
        self.assertNotIn("，", out)
        self.assertEqual(semantic_chars(out), semantic_chars(text))

    def test_process_response(self) -> None:
        class Resp:
            def __init__(self) -> None:
                self._text = "我今天其实挺累的，但是还是想把这件事做完，然后再去休息。"

            @property
            def completion_text(self):
                return self._text

            @completion_text.setter
            def completion_text(self, value) -> None:
                self._text = value

        resp = Resp()
        raw = resp.completion_text
        ExpressionPipeline(EvlConfig(enabled=True, filler_enabled=False)).process(resp)
        self.assertNotIn("。", resp.completion_text)
        self.assertNotEqual(resp.completion_text, raw)


class ConfigTest(unittest.TestCase):
    def test_defaults_on(self) -> None:
        cfg = EvlConfig()
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.min_sentence_length, 24)
        self.assertEqual(cfg.max_fragments, 3)
        self.assertTrue(cfg.filler_enabled)
        self.assertAlmostEqual(cfg.filler_rate, 0.15)
        self.assertTrue(cfg.typing_enabled)
        self.assertEqual(cfg.typing_max_chars, 40)
        self.assertTrue(cfg.fuzzer_enabled)
        self.assertAlmostEqual(cfg.fuzzer_probability, 0.35)
        self.assertFalse(cfg.imperfection_enabled)

    def test_load_config_can_disable(self) -> None:
        self.assertTrue(load_config({}).evl.enabled)
        cfg = load_config(
            {
                "evl": {
                    "enabled": False,
                    "min_sentence_length": 30,
                    "max_fragments": 2,
                }
            }
        )
        self.assertFalse(cfg.evl.enabled)
        self.assertEqual(cfg.evl.min_sentence_length, 30)
        self.assertEqual(cfg.evl.max_fragments, 2)

    def test_load_config_clamps(self) -> None:
        cfg = load_config({"evl": {"min_sentence_length": 1, "max_fragments": 99}})
        self.assertEqual(cfg.evl.min_sentence_length, 8)
        self.assertEqual(cfg.evl.max_fragments, 8)
