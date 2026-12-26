"""记忆模块化护栏：边界、统一召回、降级/冲突、写入拦截、撤销、why 展示。"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm.commands import CtmCommands  # noqa: E402
from astrbot_plugin_ctm.ctm.core.memory_caller import MemoryCaller  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import MemoryType  # noqa: E402
from astrbot_plugin_ctm.ctm.memory import recall, revoke, write  # noqa: E402
from astrbot_plugin_ctm.ctm.memory.logs import diag_for, merge_diag  # noqa: E402
from astrbot_plugin_ctm.ctm.shared.types import (  # noqa: E402
    RecallCandidate,
    RecallRequest,
    RecallResponse,
    RevokeRequest,
    WriteEvent,
)
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402


def _item(memory_id: int, content: str, score: float = 0.5):
    return SimpleNamespace(
        memory_id=memory_id,
        memory_type=MemoryType.SUMMARY,
        content=content,
        score=score,
        relevance=0.5,
        salience=0.1,
        recency=0.8,
        usage=0.9,
        reason="test",
    )


class _Short:
    def __init__(self, items=None, error: str = ""):
        self.items = items or []
        self.error = error
        self.last_error = ""

    def recall_candidates(self, signal, state):
        self.last_error = self.error
        return list(self.items)


class _Long:
    def __init__(self, text="", detail=None, error: Exception | None = None):
        self.text = text
        self.last_recall = detail or {}
        self.error = error
        self.calls = []

    async def recall(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.text


class _WriteBackend:
    def __init__(self):
        self.calls = []

    def observe_turn(self, **kwargs):
        self.calls.append(kwargs)


class _RevokeBackend:
    def __init__(self, count: int):
        self.count = count
        self.calls = []

    def forget(self, **kwargs):
        self.calls.append(kwargs)
        return self.count


class RecallModuleTest(unittest.IsolatedAsyncioTestCase):
    async def test_short_recall_returns_unified_candidates(self) -> None:
        backend = _Short([_item(7, "用户喜欢猫", 0.7)])
        response = await recall(
            RecallRequest(channel="short", session_id="s"),
            short_backend=backend,
        )
        self.assertFalse(response.degraded)
        self.assertEqual(len(response.candidates), 1)
        self.assertEqual(response.candidates[0].source, "shortterm")
        self.assertEqual(response.candidates[0].metadata["memory_id"], 7)
        self.assertGreater(response.consumed_tokens, 0)

    async def test_short_backend_error_is_degraded(self) -> None:
        backend = _Short([], error="db locked")
        response = await recall(
            RecallRequest(channel="short", session_id="s"),
            short_backend=backend,
        )
        self.assertTrue(response.degraded)
        self.assertIn("db locked", response.degraded_reason)
        self.assertEqual(response.degraded_strategy, "empty")

    async def test_missing_backend_is_degraded(self) -> None:
        response = await recall(RecallRequest(channel="long"))
        self.assertTrue(response.degraded)
        self.assertEqual(response.degraded_reason, "long_backend_unavailable")

    async def test_long_backend_exception_is_degraded(self) -> None:
        backend = _Long(error=RuntimeError("embedding timeout"))
        response = await recall(
            RecallRequest(channel="long", query="你好"), long_backend=backend
        )
        self.assertTrue(response.degraded)
        self.assertIn("embedding timeout", response.degraded_reason)

    async def test_long_recall_marks_degraded_from_backend(self) -> None:
        backend = _Long(
            "",
            detail={
                "degraded": True,
                "reason": "timeout",
                "strategy": "empty",
                "hits": 0,
                "rows": [],
            },
        )
        response = await recall(
            RecallRequest(channel="long", query="你好"), long_backend=backend
        )
        self.assertTrue(response.degraded)
        self.assertEqual(response.degraded_reason, "timeout")
        self.assertEqual(response.degraded_strategy, "empty")

    async def test_conflict_flags_without_resolution(self) -> None:
        backend = _Short(
            [
                _item(1, "用户喜欢咖啡"),
                _item(2, "用户不喜欢咖啡"),
                _item(3, "今天天气很好"),
            ]
        )
        response = await recall(
            RecallRequest(channel="short", session_id="s"),
            short_backend=backend,
        )
        self.assertTrue(response.conflict_flags)
        self.assertEqual(response.conflict_flags[0].kind, "polarity")
        self.assertTrue(response.candidates[0].conflict_flags)
        # 不消解：仍然返回全部候选
        self.assertEqual(len(response.candidates), 3)

    async def test_long_candidates_from_rows(self) -> None:
        backend = _Long(
            "[Long-Term Memory]\n- 喜欢猫",
            detail={
                "hits": 1,
                "injected": 1,
                "ids": ["abc"],
                "scores": [0.7],
                "usage": [1],
                "rows": [
                    {
                        "id": "abc",
                        "kind": "event",
                        "content": "12月去看了演出",
                        "score": 0.7,
                        "updated_at": 1798000000.0,
                    }
                ],
            },
        )
        response = await recall(
            RecallRequest(channel="long", query="演出"), long_backend=backend
        )
        self.assertFalse(response.degraded)
        self.assertEqual(response.candidates[0].kind, "event")
        self.assertEqual(response.candidates[0].id, "abc")
        self.assertGreater(response.consumed_tokens, 0)


class _SearchLong:
    def __init__(self, count: int = 6):
        self.rows = [
            {
                "id": f"r{i}",
                "kind": "event",
                "content": f"事件{i} 这一天发生了值得记住的事情" + "很长的内容" * 6,
                "importance": 0.5,
                "updated_at": 1798000000.0 + i,
            }
            for i in range(count)
        ]
        self.search_calls = 0

    def search(self, **_kwargs):
        self.search_calls += 1
        return list(self.rows)


class AgenticTest(unittest.IsolatedAsyncioTestCase):
    async def test_budget_accumulates_per_round_and_cursor(self) -> None:
        backend = _SearchLong(6)
        response = await recall(
            RecallRequest(
                channel="long",
                session_id="s",
                query="今年",
                allow_agentic=True,
                agentic_budget=25,
                agentic_max_rounds=5,
                max_items=2,
            ),
            long_backend=backend,
        )
        self.assertFalse(response.degraded)
        self.assertEqual(response.channel, "agentic")
        self.assertGreaterEqual(len(response.agentic_rounds), 2)
        self.assertLessEqual(len(response.agentic_rounds), 2)
        self.assertEqual(response.cursor, "")
        self.assertTrue(response.next_cursor)
        self.assertEqual(
            response.consumed_tokens,
            sum(r["consumed_tokens"] for r in response.agentic_rounds),
        )
        # 第二轮从游标继续：不会从头再来，耗尽后返回已有证据 + next_cursor
        response2 = await recall(
            RecallRequest(
                channel="long",
                session_id="s",
                query="今年",
                allow_agentic=True,
                agentic_budget=25,
                agentic_max_rounds=5,
                max_items=2,
                cursor=response.next_cursor,
            ),
            long_backend=backend,
        )
        self.assertTrue(response2.candidates)
        self.assertEqual(response2.next_cursor, "")
        self.assertEqual(response2.cursor, response.next_cursor)

    async def test_allow_agentic_false_does_not_use_search(self) -> None:
        backend = _SearchLong(2)
        response = await recall(
            RecallRequest(channel="long", query="x"), long_backend=backend
        )
        self.assertEqual(response.channel, "longterm")
        self.assertEqual(backend.search_calls, 0)

    async def test_agentic_unavailable_is_degraded(self) -> None:
        response = await recall(
            RecallRequest(channel="long", query="x", allow_agentic=True),
            long_backend=object(),
        )
        self.assertTrue(response.degraded)
        self.assertEqual(response.degraded_reason, "agentic_unavailable")


class WriteModuleTest(unittest.TestCase):
    def test_irony_and_roleplay_are_not_queued(self) -> None:
        backend = _WriteBackend()
        for field in ("is_irony", "is_roleplay"):
            result = write(
                WriteEvent(
                    session_id="s",
                    user_text="x",
                    assistant_text="y",
                    **{field: True},
                ),
                long_backend=backend,
            )
            self.assertTrue(result.skipped)
            self.assertFalse(result.queued)
        self.assertEqual(backend.calls, [])

    def test_normal_turn_is_queued(self) -> None:
        backend = _WriteBackend()
        result = write(
            WriteEvent(
                session_id="s",
                platform_id="p",
                sender_id="u",
                user_text="今天考试结束了",
                assistant_text="辛苦了",
            ),
            long_backend=backend,
        )
        self.assertTrue(result.queued)
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0]["user_text"], "今天考试结束了")

    def test_revoke(self) -> None:
        backend = _RevokeBackend(1)
        result = revoke(
            RevokeRequest(session_id="s", memory_id="abc"), long_backend=backend
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.revoked, 1)
        self.assertEqual(backend.calls[0]["memory_id"], "abc")

    def test_revoke_not_found(self) -> None:
        result = revoke(
            RevokeRequest(session_id="s", memory_id="none"),
            long_backend=_RevokeBackend(0),
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "not_found")


class CallerAndLogTest(unittest.TestCase):
    def test_merge_diag_keeps_degraded_and_conflicts(self) -> None:
        short = RecallResponse(
            channel="shortterm",
            candidates=[RecallCandidate(id="1", source="shortterm", kind="summary", content="a")],
            conflict_flags=[],
        )
        long = RecallResponse(
            channel="longterm",
            degraded=True,
            degraded_reason="timeout",
            degraded_strategy="empty",
            candidates=[
                RecallCandidate(
                    id="2", source="longterm", kind="event", content="b"
                )
            ],
        )
        merged = merge_diag(merge_diag({}, "short", short), "long", long)
        self.assertTrue(merged["degraded"])
        self.assertIn("long:timeout", merged["degraded_reasons"])
        self.assertEqual(set(merged["channels"]), {"short", "long"})

    def test_caller_records_diag(self) -> None:
        class Event:
            def __init__(self):
                self.extra = {}

            def get_extra(self, key):
                return self.extra.get(key)

            def set_extra(self, key, value):
                self.extra[key] = value

        caller = MemoryCaller(SimpleNamespace(memory=None, lt=None, cfg=None))
        event = Event()
        diag = caller.record_diag(
            event,
            "short",
            RecallResponse(channel="shortterm", degraded=True, degraded_reason="x"),
        )
        self.assertTrue(diag["degraded"])
        self.assertTrue(event.extra)


class BoundaryTest(unittest.TestCase):
    def test_memory_does_not_import_core(self) -> None:
        for path in (ROOT / "ctm" / "memory").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if module == "core" or module.startswith("core.") or module.endswith(".core"):
                        self.fail(f"{path} 导入 core: {module}")
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "ctm.core" or alias.name.startswith("ctm.core."):
                            self.fail(f"{path} 导入 core: {alias.name}")

    def test_only_memory_caller_imports_memory_in_core(self) -> None:
        for path in (ROOT / "ctm" / "core").glob("*.py"):
            if path.name in {"memory_caller.py", "__init__.py"}:
                continue
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if module.startswith("memory") or ".memory" in module:
                        self.fail(f"{path} 直接导入 memory: {module}")

    def test_top_level_memory_exports_only_three(self) -> None:
        import astrbot_plugin_ctm.ctm.memory as memory

        self.assertEqual(set(memory.__all__), {"recall", "write", "revoke"})


class WhyCommandTest(unittest.IsolatedAsyncioTestCase):
    async def test_why_shows_memory_diag(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            store.insert_turn_log(
                turn_id="t-mem",
                session_id="s-mem",
                injected_tokens=0,
                decision_json=json.dumps(
                    {
                        "topic_action": "continue",
                        "persona_mode": "daily",
                        "memory_consumed_tokens": 42,
                        "memory_diag": {
                            "degraded": True,
                            "degraded_reasons": ["longterm:timeout"],
                            "conflict_flags": [
                                {
                                    "kind": "polarity",
                                    "reason": "时间接近且语义相反（否定极性不同）",
                                    "detail": "喜欢 / 不喜欢",
                                }
                            ],
                        },
                    },
                    ensure_ascii=False,
                ),
            )
            plugin = SimpleNamespace(store=store)
            commands = CtmCommands(plugin)
            event = SimpleNamespace(unified_msg_origin="s-mem")
            text = await commands.why(event, [])
            self.assertIn("记忆消耗：42 tokens", text)
            self.assertIn("降级", text)
            self.assertIn("记忆冲突：1 处", text)
        finally:
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
