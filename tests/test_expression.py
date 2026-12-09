"""M3 表达编排钩子单测：人格映射、角色状态修正、开关语义、宿主回调容错。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

try:  # noqa: SIM105
    import astrbot  # noqa: F401

    HAS_ASTRBOT = True
except Exception:  # noqa: BLE001
    HAS_ASTRBOT = False

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm import character as ch  # noqa: E402
from astrbot_plugin_ctm.ctm import expression as ex  # noqa: E402
from astrbot_plugin_ctm.ctm.cognition import TurnDecision  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import PersonaMode, TopicAction  # noqa: E402


def state(*, energy: float = 0.7, mood: float = 0.55) -> ch.CharacterState:
    """构造一个仅有精力/心情的状态。"""
    return ch.CharacterState(persona_key="p", energy=energy, mood=mood)


def decision(**overrides) -> TurnDecision:
    """构造一个最小 TurnDecision。"""
    base = dict(
        turn_id="t1",
        session_id="s1",
        topic_action=TopicAction.CONTINUE,
        current_topic="话题",
        previous_topic=None,
        persona_mode=PersonaMode.DAILY,
        recall_items=[],
        injection_budget=1000,
        estimated_tokens=0,
        dropped_items=[],
        reason="test",
    )
    base.update(overrides)
    return TurnDecision(**base)


class DeriveTest(unittest.TestCase):
    def test_comfort_softens_and_segments(self) -> None:
        out = ex.derive_expression(PersonaMode.COMFORT, state())
        self.assertTrue(out["soften"])
        self.assertTrue(out["segment"])
        self.assertEqual(out["emoji_intent"], ex.EMOJI_WARM)
        self.assertIn("comfort", out["reason"])

    def test_playful_allows_emoji(self) -> None:
        out = ex.derive_expression(PersonaMode.PLAYFUL, state())
        self.assertEqual(out["emoji_intent"], ex.EMOJI_PLAYFUL)
        self.assertFalse(out["soften"])

    def test_serious_converges(self) -> None:
        out = ex.derive_expression(PersonaMode.SERIOUS, state())
        self.assertFalse(out["soften"])
        self.assertEqual(out["emoji_intent"], "")

    def test_daily_neutral(self) -> None:
        out = ex.derive_expression(PersonaMode.DAILY, state())
        self.assertEqual(
            (out["segment"], out["soften"], out["emoji_intent"]),
            (False, False, ""),
        )

    def test_low_energy_segments(self) -> None:
        out = ex.derive_expression(PersonaMode.DAILY, state(energy=0.2))
        self.assertTrue(out["segment"])
        self.assertIn("energy", out["reason"])

    def test_low_mood_softens(self) -> None:
        out = ex.derive_expression(PersonaMode.DAILY, state(mood=0.2))
        self.assertTrue(out["soften"])
        self.assertIn("mood", out["reason"])

    def test_invalid_mode_falls_back_to_daily(self) -> None:
        out = ex.derive_expression("nonsense", None)
        self.assertFalse(out["segment"])
        self.assertFalse(out["soften"])

    def test_character_optional(self) -> None:
        out = ex.derive_expression(PersonaMode.COMFORT, None)
        self.assertTrue(out["soften"])


class DecisionPayloadTest(unittest.TestCase):
    def test_expression_none_omitted(self) -> None:
        payload = decision().to_dict()
        self.assertNotIn("expression", payload)

    def test_expression_included_when_set(self) -> None:
        expr = ex.derive_expression(PersonaMode.PLAYFUL, state())
        payload = decision(expression=expr).to_dict()
        self.assertEqual(payload["expression"]["emoji_intent"], ex.EMOJI_PLAYFUL)
        for key in ("segment", "soften", "emoji_intent", "reason"):
            self.assertIn(key, payload["expression"])


class ConfigTest(unittest.TestCase):
    def test_expression_default_on_and_can_disable(self) -> None:
        self.assertTrue(load_config({}).expression.enabled)
        self.assertFalse(
            load_config({"expression": {"enabled": False}}).expression.enabled
        )


@unittest.skipUnless(HAS_ASTRBOT, "AstrBot runtime not installed")
class PluginExpressionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        import astrbot_plugin_ctm.main as plugin_main
        from types import SimpleNamespace

        self.module = plugin_main
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = str(Path(self._tmp.name) / "ctm.db")
        self._ns = SimpleNamespace

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make(self, **extra):
        raw = {
            "basic": {"db_path": self.db_path},
            "topic": {
                "mode": "hint",
                "aggregation_enabled": False,
                "judge_enabled": False,
            },
            "longterm": {"enabled": False},
        }
        raw.update(extra)
        plugin = self.module.CtmPlugin(_FakeContext(), raw)
        plugin.store.init()
        return plugin

    async def test_expression_flag_exposed_by_default(self) -> None:
        plugin = self.make()
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
            extra = event.get_extra(self.module.EXPRESSION_EXTRA)
            self.assertIsInstance(extra, dict)
            decision = event.get_extra(self.module.DECISION_EXTRA)
            self.assertEqual(decision.expression, extra)
            payload = plugin._decision_payload(decision, event)  # noqa: SLF001
            self.assertIn("expression", payload)
        finally:
            plugin.store.close()

    async def test_disabled_expression_absent(self) -> None:
        plugin = self.make(expression={"enabled": False})
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
            decision = event.get_extra(self.module.DECISION_EXTRA)
            self.assertIsNone(decision.expression)
            self.assertIsNone(event.get_extra(self.module.EXPRESSION_EXTRA))
            payload = plugin._decision_payload(decision, event)  # noqa: SLF001
            self.assertNotIn("expression", payload)
        finally:
            plugin.store.close()

    async def test_host_callback_receives_and_errors_are_swallowed(self) -> None:
        import astrbot.core.star.star as star_mod

        plugin = self.make()
        calls: list[dict] = []

        class GoodHost:
            async def on_ctm_expression(self, expr, dec):
                calls.append(expr)

        class BadHost:
            def on_ctm_expression(self, expr, dec):
                raise RuntimeError("host boom")

        old = star_mod.star_map
        star_mod.star_map = {
            "good": self._ns(star_cls=GoodHost(), name="good", activated=True),
            "bad": self._ns(star_cls=BadHost(), name="bad", activated=True),
        }
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
        finally:
            star_mod.star_map = old
            plugin.store.close()
        self.assertEqual(len(calls), 1)


class _FakeContext:
    conversation_manager = None
    provider_manager = None

    def get_config(self, umo=None):
        return None

    def register_web_api(self, *args, **kwargs):
        return None

    def get_using_provider(self, *args, **kwargs):
        return None


class _FakeMessage:
    message_id = "m1"
    message: list = []


class _FakeEvent:
    def __init__(self, text: str = "今天先聊工作安排", umo: str = "t:FriendMessage:u1"):
        self.unified_msg_origin = umo
        self.message_str = text
        self.message_obj = _FakeMessage()
        self._extras: dict = {}

    def get_sender_id(self) -> str:
        return "u1"

    def get_group_id(self) -> str:
        return ""

    def get_platform_id(self) -> str:
        return "t"

    def is_admin(self) -> bool:
        return True

    def set_extra(self, key, value) -> None:
        self._extras[key] = value

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)


if __name__ == "__main__":
    unittest.main()
