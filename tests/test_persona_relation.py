"""P3 人格路由与关系微调单测。"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import RelationshipConfig, load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import PersonaMode  # noqa: E402
from astrbot_plugin_ctm.ctm.intent.persona_router import (  # noqa: E402
    PersonaRouter,
    suggest,
)
from astrbot_plugin_ctm.ctm.relationship import RelationshipManager  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402


def intent(acts=None, relational=None, valence=0.0, arousal=0.3, target="assistant"):
    return {
        "dialogue_acts": acts or [],
        "relational_intent": relational or [],
        "emotion": {"valence": valence, "arousal": arousal, "target": target},
    }


class SuggestTest(unittest.TestCase):
    def test_comfort(self) -> None:
        mode, _ = suggest(
            intent(["express_emotion"], valence=-0.5, target="user_self")
        )
        self.assertEqual(mode, PersonaMode.COMFORT)

    def test_serious_for_complain_pressure(self) -> None:
        mode, _ = suggest(
            intent(["complain"], ["mild_pressure"], target="assistant")
        )
        self.assertEqual(mode, PersonaMode.SERIOUS)

    def test_playful_for_low_arousal_irony(self) -> None:
        mode, _ = suggest(intent(["irony"], valence=-0.1, arousal=0.3))
        self.assertEqual(mode, PersonaMode.PLAYFUL)

    def test_daily_for_polite_request(self) -> None:
        mode, _ = suggest(intent(["request_action"], ["giving_face"]))
        self.assertEqual(mode, PersonaMode.DAILY)

    def test_boundary_serious(self) -> None:
        mode, _ = suggest(intent(["reject"], ["boundary_setting"]))
        self.assertEqual(mode, PersonaMode.SERIOUS)

    def test_no_match(self) -> None:
        self.assertIsNone(suggest(intent(["small_talk"]))[0])
        self.assertIsNone(suggest(None)[0])


class RouterTest(unittest.TestCase):
    def test_min_residence_and_switch(self) -> None:
        router = PersonaRouter(2)
        first = router.route("s", PersonaMode.DAILY, None)
        self.assertEqual(first.mode, PersonaMode.DAILY)
        # 第 2 轮驻留不足：保持 daily，但记录建议
        stay = router.route(
            "s", PersonaMode.DAILY, intent(["complain"], ["mild_pressure"])
        )
        self.assertEqual(stay.mode, PersonaMode.DAILY)
        self.assertEqual(stay.suggested, PersonaMode.SERIOUS)
        # 第 3 轮允许切换
        switch = router.route(
            "s", PersonaMode.DAILY, intent(["complain"], ["mild_pressure"])
        )
        self.assertEqual(switch.mode, PersonaMode.SERIOUS)
        self.assertTrue(switch.changed)

    def test_shadow_does_not_switch(self) -> None:
        router = PersonaRouter(1)
        router.route("s", PersonaMode.DAILY, None)
        out = router.route(
            "s", PersonaMode.DAILY, intent(["complain"], ["mild_pressure"]), shadow=True
        )
        self.assertEqual(out.mode, PersonaMode.DAILY)
        self.assertEqual(out.suggested, PersonaMode.SERIOUS)

    def test_high_rule_does_not_switch_to_weak_signal(self) -> None:
        router = PersonaRouter(1)
        router.route("s", PersonaMode.DAILY, None)
        out = router.route("s", PersonaMode.DAILY, None)
        self.assertEqual(out.mode, PersonaMode.DAILY)


class RelationshipIntentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Store(Path(tempfile.mkdtemp()) / "rel.db")
        self.store.init()
        self.manager = RelationshipManager(self.store, RelationshipConfig())

    def _signal(self):
        return SimpleNamespace(session_id="s", text="", emotion_score=0.0)

    def test_mild_pressure_raises_tension(self) -> None:
        state = self.manager.load("s")
        state.tension = 0.2
        state.updated_at = time.time()
        self.manager.save(state)
        out = self.manager.update_after_turn(
            self._signal(), None, "", intent=intent(["complain"], ["mild_pressure"])
        )
        self.assertGreater(out.tension, 0.2)

    def test_giving_face_lowers_tension_and_raises_intimacy(self) -> None:
        state = self.manager.load("s")
        state.tension = 0.3
        state.intimacy = 0.5
        state.updated_at = time.time()
        self.manager.save(state)
        out = self.manager.update_after_turn(
            self._signal(), None, "", intent=intent(["request_action"], ["giving_face"])
        )
        self.assertLess(out.tension, 0.3)
        self.assertGreater(out.intimacy, 0.5)

    def test_no_intent_no_change_to_mood(self) -> None:
        state = self.manager.load("s")
        state.intimacy = 0.5
        state.updated_at = time.time()
        self.manager.save(state)
        out = self.manager.update_after_turn(self._signal(), None, "")
        self.assertAlmostEqual(out.intimacy, 0.5, places=6)


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        cfg = load_config({}).intent
        self.assertTrue(cfg.persona_router)
        self.assertFalse(cfg.persona_shadow)
        self.assertEqual(cfg.min_residence_turns, 2)
        self.assertTrue(cfg.relation_nudge)

    def test_override(self) -> None:
        cfg = load_config(
            {
                "intent": {
                    "persona_shadow": True,
                    "min_residence_turns": 3,
                    "relation_nudge": False,
                }
            }
        ).intent
        self.assertTrue(cfg.persona_shadow)
        self.assertEqual(cfg.min_residence_turns, 3)
        self.assertFalse(cfg.relation_nudge)


if __name__ == "__main__":
    unittest.main()
