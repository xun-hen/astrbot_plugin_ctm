"""意图规则层 / 注入 / 配置单测（P1）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm import intent as intent_mod  # noqa: E402
from astrbot_plugin_ctm.ctm.cognition import TurnDecision  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import TopicAction, PersonaMode  # noqa: E402
from astrbot_plugin_ctm.ctm.intent import schema  # noqa: E402


class RulesTest(unittest.TestCase):
    def test_request_action(self) -> None:
        result = intent_mod.analyze("能不能帮我看看这个报错")
        self.assertIsNotNone(result)
        self.assertEqual(result.dialogue_acts, (schema.DialogueAct.REQUEST_ACTION,))
        self.assertGreaterEqual(result.confidence, 0.85)

    def test_counterexample_not_request(self) -> None:
        result = intent_mod.analyze("能不能别说了")
        self.assertIsNotNone(result)
        self.assertEqual(result.dialogue_acts, (schema.DialogueAct.COMPLAIN,))
        self.assertLess(result.emotion.valence, 0)
        self.assertEqual(result.emotion.target, schema.EmotionTarget.ASSISTANT)

    def test_complain_and_relation(self) -> None:
        result = intent_mod.analyze("你怎么又这样，不是这个意思")
        self.assertIn(schema.DialogueAct.COMPLAIN, result.dialogue_acts)
        self.assertIn(schema.RelationalIntent.MILD_PRESSURE, result.relational_intent)

    def test_reject_thank_apologize_irony(self) -> None:
        # 拒绝优先于致谢：一句话同时含两者时按更明确的拒绝处理。
        self.assertEqual(
            intent_mod.analyze("不用了，谢谢").dialogue_acts,
            (schema.DialogueAct.REJECT,),
        )
        self.assertEqual(
            intent_mod.analyze("算了，先不要").dialogue_acts,
            (schema.DialogueAct.REJECT,),
        )
        self.assertEqual(
            intent_mod.analyze("抱歉，是我弄错了").dialogue_acts,
            (schema.DialogueAct.APOLOGIZE,),
        )
        self.assertEqual(
            intent_mod.analyze("行吧你厉害").dialogue_acts,
            (schema.DialogueAct.IRONY,),
        )

    def test_no_match_returns_none(self) -> None:
        self.assertIsNone(intent_mod.analyze("今天天气不错"))
        self.assertIsNone(intent_mod.analyze(""))


class InjectTest(unittest.TestCase):
    def test_render_format_and_limit(self) -> None:
        result = intent_mod.analyze("你能不能别说了")
        text = intent_mod.render(result)
        self.assertTrue(text.startswith("[本轮意图分析]"))
        self.assertIn("对话行为：", text)
        self.assertIn("回应建议：", text)
        self.assertLessEqual(len(text), 150)
        self.assertLessEqual(len(text.splitlines()), 5)

    def test_low_confidence_single_line(self) -> None:
        result = schema.IntentResult(
            dialogue_acts=(schema.DialogueAct.UNKNOWN,),
            confidence=0.2,
        )
        text = intent_mod.render(result)
        self.assertEqual(text, "[本轮意图分析]\n意图不明确，可先简短确认。")

    def test_none_renders_empty(self) -> None:
        self.assertEqual(intent_mod.render(None), "")

    def test_dict_roundtrip(self) -> None:
        result = intent_mod.analyze("帮我看看")
        data = result.to_dict()
        again = schema.IntentResult.from_dict(data)
        self.assertEqual(again.to_dict(), data)
        self.assertEqual(again.dialogue_acts, result.dialogue_acts)


class DecisionPayloadTest(unittest.TestCase):
    def _decision(self, intent=None):
        return TurnDecision(
            turn_id="t1",
            session_id="s",
            topic_action=TopicAction.CONTINUE,
            current_topic="x",
            previous_topic=None,
            persona_mode=PersonaMode.DAILY,
            recall_items=[],
            injection_budget=1000,
            estimated_tokens=0,
            dropped_items=[],
            reason="",
            intent=intent,
        )

    def test_intent_omitted_when_none(self) -> None:
        self.assertNotIn("intent", self._decision().to_dict())

    def test_intent_included(self) -> None:
        payload = self._decision({"dialogue_acts": ["thank"]}).to_dict()
        self.assertEqual(payload["intent"]["dialogue_acts"], ["thank"])


class ConfigTest(unittest.TestCase):
    def test_default_on(self) -> None:
        cfg = load_config({})
        self.assertTrue(cfg.intent.enabled)
        self.assertTrue(cfg.intent.rules_enabled)
        self.assertTrue(cfg.intent.inject)

    def test_can_disable(self) -> None:
        cfg = load_config({"intent": {"enabled": False, "inject": False}})
        self.assertFalse(cfg.intent.enabled)
        self.assertFalse(cfg.intent.inject)
