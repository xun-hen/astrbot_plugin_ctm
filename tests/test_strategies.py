"""M4 策略可视化单测：统计聚合、关系序列、一次性覆盖（TTL/单次/并发/审计）。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

try:  # noqa: SIM105
    import astrbot  # noqa: F401

    HAS_ASTRBOT = True
except Exception:  # noqa: BLE001
    HAS_ASTRBOT = False

from astrbot_plugin_ctm.ctm import strategies  # noqa: E402
from astrbot_plugin_ctm.ctm.overrides import (  # noqa: E402
    OVERRIDE_TTL_SECONDS,
    JudgeOverride,
)
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402

NOW = 1_800_000_000.0


def log_row(
    turn_id: str,
    *,
    source: str = "heuristic",
    verdict: str = "continue",
    similarity: float = 0.3,
    action: str = "continue",
    session: str = "webchat:FriendMessage:u1",
    at: float = NOW,
    relationship: dict | None = None,
    character: dict | None = None,
    expression: dict | None = None,
) -> dict:
    decision = {
        "topic_action": action,
        "persona_mode": "daily",
        "judge_source": source,
        "judge_verdict": verdict,
        "judge_similarity": similarity,
        "judge_reason": "test",
    }
    if relationship is not None:
        decision["relationship"] = relationship
    if character is not None:
        decision["character"] = character
    if expression is not None:
        decision["expression"] = expression
    return {
        "turn_id": turn_id,
        "session_id": session,
        "created_at": at,
        "injected_tokens": 10,
        "decision_json": json.dumps(decision, ensure_ascii=False),
    }


class SummarizeTest(unittest.TestCase):
    def test_sources_verdicts_buckets(self) -> None:
        rows = [
            log_row("a", source="heuristic", verdict="continue", similarity=0.05),
            log_row("b", source="llm", verdict="new_topic", similarity=0.85),
            log_row("c", source="llm", verdict="new_topic", similarity=0.95),
            {"turn_id": "bad", "session_id": "s", "decision_json": "{not json"},
        ]
        data = strategies.summarize_strategies(rows)
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["sources"]["llm"], 2)
        self.assertEqual(data["sources"]["unknown"], 1)
        self.assertEqual(data["verdicts"]["new_topic"], 2)
        buckets = {item["label"]: item["count"] for item in data["similarity_buckets"]}
        self.assertEqual(buckets["0.0-0.2"], 1)
        self.assertEqual(buckets["0.8-1.0"], 2)
        self.assertEqual(len(data["recent"]), 3)

    def test_recent_carries_character_expression(self) -> None:
        rows = [
            log_row(
                "a",
                character={"energy": 0.3, "mood": 0.4},
                expression={"segment": True, "soften": True, "emoji_intent": "warm"},
            )
        ]
        data = strategies.summarize_strategies(rows)
        recent = data["recent"][0]
        self.assertEqual(recent["character"]["energy"], 0.3)
        self.assertTrue(recent["expression"]["soften"])

    def test_relation_series(self) -> None:
        rows = [
            log_row("a", relationship={"tension": 0.2, "intimacy": 0.6}, at=NOW - 60),
            log_row("b", relationship={"tension": 0.7, "intimacy": 0.5}, at=NOW),
            log_row("c", session="qq:x:1", relationship={"tension": 0.9, "intimacy": 0.1}, at=NOW + 10),
            log_row("d"),
        ]
        series = strategies.relation_series(rows)
        self.assertEqual([item["turn_id"] for item in series], ["a", "b", "c"])
        self.assertAlmostEqual(series[1]["tension"], 0.7)
        filtered = strategies.relation_series(rows, session_id="webchat:FriendMessage:u1")
        self.assertEqual(len(filtered), 2)
        self.assertEqual(strategies.relation_series(rows, limit=1)[-1]["turn_id"], "c")


class OverrideTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_set_peek_take_once(self) -> None:
        override = JudgeOverride(self.store)
        override.set("s1", "hard_switch", now=NOW)
        self.assertEqual(override.peek("s1", now=NOW)["action"], "hard_switch")
        self.assertEqual(override.take("s1", now=NOW), "hard_switch")
        self.assertIsNone(override.take("s1", now=NOW), "只生效一次")

    def test_ttl_expiry(self) -> None:
        override = JudgeOverride(self.store)
        override.set("s1", "continue", now=NOW)
        self.assertIsNone(
            override.take("s1", now=NOW + OVERRIDE_TTL_SECONDS + 1), "过期后不生效"
        )
        self.assertIsNone(override.peek("s1", now=NOW))

    def test_invalid_action_and_session(self) -> None:
        override = JudgeOverride(self.store)
        with self.assertRaises(ValueError):
            override.set("s1", "explode", now=NOW)
        with self.assertRaises(ValueError):
            override.set("", "continue", now=NOW)

    def test_audit_records_set_used(self) -> None:
        override = JudgeOverride(self.store)
        override.set("s1", "soft_boundary", now=NOW)
        override.take("s1", now=NOW + 1)
        audit = override.audit()
        self.assertEqual(audit[0]["event"], "used")
        self.assertEqual(audit[1]["event"], "set")
        self.assertEqual(audit[0]["action"], "soft_boundary")

    def test_concurrent_take_only_one_wins(self) -> None:
        override = JudgeOverride(self.store)
        override.set("s1", "continue", now=NOW)
        results: list[str | None] = []
        lock = threading.Lock()

        def worker() -> None:
            value = override.take("s1", now=NOW)
            with lock:
                results.append(value)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("continue"), 1)
        self.assertEqual(results.count(None), 5)


@unittest.skipUnless(HAS_ASTRBOT, "AstrBot runtime not installed")
class PluginOverrideTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        import astrbot_plugin_ctm.main as plugin_main

        self.module = plugin_main
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = str(Path(self._tmp.name) / "ctm.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make(self):
        plugin = self.module.CtmPlugin(
            _FakeContext(),
            {
                "basic": {"db_path": self.db_path},
                "topic": {
                    "mode": "hint",
                    "aggregation_enabled": False,
                    "judge_enabled": False,
                },
                "longterm": {"enabled": False},
            },
        )
        plugin.store.init()
        return plugin

    async def test_override_applies_to_one_turn_only(self) -> None:
        plugin = self.make()
        try:
            plugin.judge_override.set(
                "t:FriendMessage:u1", "hard_switch", now=__import__("time").time()
            )
            event = _FakeEvent()
            await plugin.on_message(event)
            decision = event.get_extra(self.module.DECISION_EXTRA)
            self.assertEqual(decision.topic_action.value, "hard_switch")
            event2 = _FakeEvent()
            await plugin.on_message(event2)
            decision2 = event2.get_extra(self.module.DECISION_EXTRA)
            self.assertNotEqual(decision2.topic_action.value, "hard_switch")
            payload = plugin._decision_payload(decision, event)  # noqa: SLF001
            self.assertIn("relationship", payload)
        finally:
            plugin.store.close()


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
