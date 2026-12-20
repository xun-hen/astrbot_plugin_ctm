"""回归护栏：新增开关（M1/M2）全部关闭时，注入输出与旧版逐字节一致。

对应 ROADMAP §11.1：新增 `tests/test_injection_snapshot.py`，锁定「全部新开关关闭」
时的注入输出。需要 AstrBot 运行时的用例用 `skipUnless`；纯标准库部分始终执行。
"""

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
from astrbot_plugin_ctm.ctm.cognition import TurnDecision  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import PersonaMode, TopicAction  # noqa: E402
from astrbot_plugin_ctm.ctm.injection import InjectionBuilder  # noqa: E402


def sample_decision() -> TurnDecision:
    """固定决策：只依赖主题/人格/关系，不含新模块字段。"""
    return TurnDecision(
        turn_id="turn-snapshot",
        session_id="s1",
        topic_action=TopicAction.CONTINUE,
        current_topic="周末看展",
        previous_topic=None,
        persona_mode=PersonaMode.DAILY,
        recall_items=[],
        injection_budget=1000,
        estimated_tokens=0,
        dropped_items=[],
        reason="snapshot",
    )


class SnapshotPureTest(unittest.TestCase):
    def test_new_switches_do_not_change_decision_block(self) -> None:
        """启用新模块不得改变 `InjectionBuilder.build()` 的输出（注入是独立段）。"""
        baseline = InjectionBuilder(load_config({})).build(sample_decision())
        with_new = InjectionBuilder(
            load_config(
                {
                    "character": {"enabled": True, "inject": True},
                    "proactive": {"enabled": True},
                }
            )
        ).build(sample_decision())
        self.assertEqual(baseline, with_new)
        self.assertNotIn("角色此刻", baseline)

    def test_new_switches_default_on(self) -> None:
        cfg = load_config({})
        self.assertTrue(cfg.character.enabled)
        self.assertTrue(cfg.proactive.enabled)
        self.assertTrue(cfg.expression.enabled)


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


class _FakeRequest:
    def __init__(self) -> None:
        self.system_prompt = "你是助手。"
        self.prompt = "今天先聊工作安排"
        self.extra_user_content_parts: list = []


@unittest.skipUnless(HAS_ASTRBOT, "AstrBot runtime not installed")
class SnapshotPluginTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        import astrbot_plugin_ctm.main as plugin_main

        self.module = plugin_main
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = str(Path(self._tmp.name) / "ctm.db")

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

    async def test_character_optout_has_no_segment(self) -> None:
        plugin = self.make(character={"enabled": False})
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
            req = _FakeRequest()
            await plugin.on_llm_request(event, req)
            joined = "".join(
                str(getattr(part, "text", ""))
                for part in req.extra_user_content_parts
            )
            self.assertIn("【话题状态】", joined)
            self.assertNotIn("角色此刻", joined)
            payload = plugin._decision_payload(  # noqa: SLF001
                event.get_extra(self.module.DECISION_EXTRA), event
            )
            self.assertNotIn("character", payload)
        finally:
            plugin.store.close()

    async def test_character_enabled_injects_separate_part(self) -> None:
        plugin = self.make(character={"enabled": True, "inject": True})
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
            req = _FakeRequest()
            req.system_prompt = "你是助手。"
            await plugin.on_llm_request(event, req)
            joined = "".join(
                str(getattr(part, "text", ""))
                for part in req.extra_user_content_parts
            )
            self.assertIn("角色此刻", joined)
            self.assertEqual(req.system_prompt, "你是助手。")
            payload = plugin._decision_payload(  # noqa: SLF001
                event.get_extra(self.module.DECISION_EXTRA), event
            )
            snapshot = payload.get("character")
            self.assertIsInstance(snapshot, dict)
            for key in ("energy", "mood", "time_context", "reasons"):
                self.assertIn(key, snapshot)
        finally:
            plugin.store.close()

    async def test_character_dropped_when_budget_insufficient(self) -> None:
        plugin = self.make(character={"enabled": True, "inject": True})
        try:
            event = _FakeEvent()
            await plugin.on_message(event)
            req = _FakeRequest()
            remaining = await plugin._inject_character(  # noqa: SLF001
                event, req, event.unified_msg_origin, remaining=1
            )
            self.assertEqual(remaining, 1, "预算不足时应整段丢弃且不扣预算")
            self.assertEqual(req.extra_user_content_parts, [])
        finally:
            plugin.store.close()


if __name__ == "__main__":
    unittest.main()
