"""意图模型层与融合层单测（不依赖真实模型）。"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.intent import IntentJudge, fusion, llm_judge, parse_intent, schema  # noqa: E402
from astrbot_plugin_ctm.ctm.intent.llm_judge import build_user_prompt  # noqa: E402

GOOD = {
    "dialogue_acts": ["request_action", "complain"],
    "implicature": "想要帮助但有点不满",
    "emotion": {"valence": -0.3, "arousal": 0.5, "target": "assistant"},
    "relational_intent": ["mild_pressure"],
    "response_hint": "先接情绪再给做法",
    "confidence": 0.8,
}


class ParseTest(unittest.TestCase):
    def test_parse_plain_and_fenced(self) -> None:
        result = parse_intent(json.dumps(GOOD))
        self.assertIsNotNone(result)
        self.assertEqual(
            result.dialogue_acts,
            (schema.DialogueAct.REQUEST_ACTION, schema.DialogueAct.COMPLAIN),
        )
        self.assertEqual(result.emotion.target, schema.EmotionTarget.ASSISTANT)
        fenced = parse_intent("```json\n" + json.dumps(GOOD) + "\n```")
        self.assertIsNotNone(fenced)

    def test_invalid_values_filtered(self) -> None:
        result = parse_intent(
            json.dumps(
                {
                    "dialogue_acts": ["thank", "bogus"],
                    "relation_intent": ["bogus"],
                    "relational_intent": ["bonding", "bogus"],
                    "emotion": {"valence": 9, "arousal": -1, "target": "bogus"},
                    "confidence": 9,
                    "response_hint": "x" * 100,
                }
            )
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.dialogue_acts, (schema.DialogueAct.THANK,))
        self.assertEqual(result.relational_intent, (schema.RelationalIntent.BONDING,))
        self.assertEqual(result.emotion.target, schema.EmotionTarget.TOPIC)
        self.assertEqual(result.emotion.valence, 1.0)
        self.assertEqual(result.emotion.arousal, 0.0)
        self.assertLessEqual(len(result.response_hint), 60)

    def test_invalid_json_returns_none(self) -> None:
        self.assertIsNone(parse_intent("not json"))
        self.assertIsNone(parse_intent("```json\n{bad}\n```"))
        self.assertIsNone(parse_intent(""))
        self.assertIsNone(parse_intent("[]"))

    def test_build_prompt(self) -> None:
        prompt = build_user_prompt(
            "你根本不懂", recent=["你好", "在吗"], last_assistant="我在"
        )
        self.assertIn("用户最新消息：你根本不懂", prompt)
        self.assertIn("助手上一句：我在", prompt)


class FakeProvider:
    def __init__(self, replies: list[str | Exception], delay: float = 0.0) -> None:
        self.replies = replies
        self.calls = 0
        self.delay = delay

    async def text_chat(self, **kwargs):
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        if isinstance(reply, Exception):
            raise reply
        return type("Resp", (), {"completion_text": reply})()


def getter(provider):
    async def _get(session_id: str):
        return provider

    return _get


class JudgeTest(unittest.IsolatedAsyncioTestCase):
    async def test_valid_json(self) -> None:
        provider = FakeProvider([json.dumps(GOOD)])
        judge = IntentJudge(provider_getter=getter(provider))
        result = await judge.judge(session_id="s", message="帮我看看，你怎么又这样")
        self.assertIsNotNone(result)
        self.assertEqual(result.confidence, 0.8)
        self.assertEqual(provider.calls, 1)

    async def test_retry_once_on_bad_json(self) -> None:
        provider = FakeProvider(["不是 JSON", json.dumps(GOOD)])
        judge = IntentJudge(provider_getter=getter(provider))
        result = await judge.judge(session_id="s", message="hi")
        self.assertIsNotNone(result)
        self.assertEqual(provider.calls, 2)

    async def test_two_bad_json_returns_none(self) -> None:
        provider = FakeProvider(["bad", "still bad"])
        judge = IntentJudge(provider_getter=getter(provider))
        self.assertIsNone(await judge.judge(session_id="s", message="hi"))
        self.assertEqual(provider.calls, 2)

    async def test_provider_exception_returns_none(self) -> None:
        provider = FakeProvider([RuntimeError("boom")])
        judge = IntentJudge(provider_getter=getter(provider))
        self.assertIsNone(await judge.judge(session_id="s", message="hi"))
        self.assertEqual(provider.calls, 1)

    async def test_timeout_returns_none(self) -> None:
        provider = FakeProvider([json.dumps(GOOD)], delay=1.2)
        judge = IntentJudge(
            provider_getter=getter(provider), timeout_seconds=1.0
        )
        self.assertIsNone(await judge.judge(session_id="s", message="hi"))

    async def test_no_provider(self) -> None:
        async def none_getter(session_id: str):
            return None

        judge = IntentJudge(provider_getter=none_getter)
        self.assertIsNone(await judge.judge(session_id="s", message="hi"))


class FusionTest(unittest.TestCase):
    def _rule(self):
        from astrbot_plugin_ctm.ctm.intent import analyze

        return analyze("帮我看看")

    def test_both_none(self) -> None:
        self.assertIsNone(fusion.fuse(None, None))

    def test_rule_only_and_model_only(self) -> None:
        rule = self._rule()
        model = parse_intent(json.dumps(GOOD))
        self.assertEqual(fusion.fuse(rule, None).source, "rules")
        self.assertEqual(fusion.fuse(None, model).source, "llm")

    def test_both_union_and_model_emotion(self) -> None:
        rule = self._rule()
        model = parse_intent(json.dumps(GOOD))
        merged = fusion.fuse(rule, model)
        self.assertEqual(merged.source, "fusion")
        self.assertIn(
            schema.DialogueAct.REQUEST_ACTION, merged.dialogue_acts
        )
        self.assertIn(schema.DialogueAct.COMPLAIN, merged.dialogue_acts)
        self.assertEqual(merged.emotion.valence, -0.3)
        self.assertEqual(merged.response_hint, "先接情绪再给做法")
        self.assertEqual(merged.confidence, max(rule.confidence, model.confidence))
        self.assertIn(
            schema.RelationalIntent.MILD_PRESSURE, merged.relational_intent
        )


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        cfg = load_config({}).intent
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.model_mode, "parallel")
        self.assertEqual(cfg.provider_id, "")
        self.assertAlmostEqual(cfg.timeout_seconds, 3.0)

    def test_overrides_and_validation(self) -> None:
        cfg = load_config(
            {
                "intent": {
                    "model_mode": "off",
                    "timeout_seconds": 99,
                    "provider_id": "cheap",
                }
            }
        ).intent
        self.assertEqual(cfg.model_mode, "off")
        self.assertEqual(cfg.provider_id, "cheap")
        self.assertEqual(cfg.timeout_seconds, 30.0)
        bad = load_config({"intent": {"model_mode": "weird"}}).intent
        self.assertEqual(bad.model_mode, "parallel")


if __name__ == "__main__":
    unittest.main()
