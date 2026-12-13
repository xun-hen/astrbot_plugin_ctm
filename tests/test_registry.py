"""M5 拓展注册机制单测：纯函数契约、失败隔离、规范化与接线。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm import registry  # noqa: E402


def context() -> dict[str, Any]:
    return {
        "now": 1000.0,
        "relationships": [],
        "tasks": [],
        "sources": ("promise",),
    }


class RegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        registry.unregister_all()
        registry.unfreeze()

    def tearDown(self) -> None:
        registry.unregister_all()
        registry.unfreeze()

    def test_candidate_normalized_and_kept_best(self) -> None:
        @registry.register_candidate_source
        def source(ctx):
            return [
                {
                    "session_id": "webchat:Friend:u1",
                    "kind": "custom",
                    "content_hint": "  " + "x" * 200,
                    "confidence": 2.5,
                    "reason": "custom",
                }
            ]

        items = registry.collect_candidates(context())
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "custom")
        self.assertEqual(items[0]["confidence"], 1.0)
        self.assertEqual(len(items[0]["content_hint"]), registry.MAX_HINT_CHARS)

    def test_invalid_candidates_dropped(self) -> None:
        @registry.register_candidate_source
        def source(ctx):
            return [
                None,
                {"session_id": "", "kind": "x", "content_hint": "h"},
                {"session_id": "s", "kind": "", "content_hint": "h"},
                {"session_id": "s", "kind": "k", "content_hint": ""},
            ]

        self.assertEqual(registry.collect_candidates(context()), [])

    def test_one_bad_source_does_not_break_others(self) -> None:
        @registry.register_candidate_source
        def boom(ctx):
            raise RuntimeError("boom")

        @registry.register_candidate_source
        def good(ctx):
            return [{"session_id": "s", "kind": "k", "content_hint": "hi"}]

        items = registry.collect_candidates(context())
        self.assertEqual([item["content_hint"] for item in items], ["hi"])

    def test_expression_modifier_merges_and_isolates(self) -> None:
        @registry.register_expression_modifier
        def boom(expression, ctx):
            raise ValueError("nope")

        @registry.register_expression_modifier
        def soften(expression, ctx):
            return {"soften": True, "emoji_intent": "warm", "reason": "ext"}

        out = registry.apply_expression_modifiers(
            {"segment": False, "soften": False, "emoji_intent": "", "reason": "base"},
            {"persona_mode": "daily"},
        )
        self.assertTrue(out["soften"])
        self.assertEqual(out["emoji_intent"], "warm")
        self.assertIn("base", out["reason"])
        self.assertIn("ext", out["reason"])

    def test_unknown_expression_keys_ignored(self) -> None:
        @registry.register_expression_modifier
        def evil(expression, ctx):
            return {"segment": 1, "eval": "rm -rf /"}

        out = registry.apply_expression_modifiers(
            {"segment": False, "soften": False, "emoji_intent": "", "reason": ""},
            {},
        )
        self.assertTrue(out["segment"])
        self.assertNotIn("eval", out)

    def test_register_frozen_raises(self) -> None:
        registry.freeze()
        with self.assertRaises(RuntimeError):
            registry.register_candidate_source(lambda ctx: [])

    def test_counts(self) -> None:
        registry.register_candidate_source(lambda ctx: [])
        registry.register_expression_modifier(lambda expression, ctx: None)
        self.assertEqual(
            registry.registered_counts(), {"candidates": 1, "modifiers": 1}
        )


class ProactiveIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        registry.unregister_all()
        registry.unfreeze()

    def tearDown(self) -> None:
        registry.unregister_all()
        registry.unfreeze()

    async def test_extension_candidate_reaches_scan(self) -> None:
        from astrbot_plugin_ctm.config import ProactiveConfig
        from astrbot_plugin_ctm.ctm.proactive import ProactiveManager

        class Store:
            def list_relationships(self, limit=200):
                return []

            def session_last_active(self, session_id):
                return 0.0

            def get_meta(self, key, default=None):
                return default

            def count_intents_today(self, *args, **kwargs):
                return 0

            def has_proactive_intent(self, *args, **kwargs):
                return False

        @registry.register_candidate_source
        def source(ctx):
            assert ctx["now"] == 1234.0
            return [
                {
                    "session_id": "webchat:Friend:u1",
                    "kind": "custom",
                    "content_hint": "拓展候选",
                    "confidence": 0.95,
                }
            ]

        manager = ProactiveManager(
            store=Store(),
            lt_store=None,
            cfg=ProactiveConfig(enabled=True),
            clock=lambda: 1234.0,
        )
        candidates = await manager.collect_candidates(1234.0)
        self.assertTrue(
            any(c.kind == "custom" and c.content_hint == "拓展候选" for c in candidates)
        )
