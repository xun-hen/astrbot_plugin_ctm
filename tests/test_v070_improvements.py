"""v0.7.0 改进项回归测试（纯标准库，不加载 AstrBot）。

覆盖改进清单剩余的 5 项：
- 问题 3：短消息与「最近消息」重叠时判延续，不再一刀切交模型；
- 问题 5：同义条目按相似度合并，而不是各占一行；
- 问题 8：按 session 前缀清理测试会话 + 探针会话不抽取；
- 问题 9：`/ctm why` 回放上一轮判定原因（决策里带 judge 字段）；
- 问题 11：单一预算，长期记忆用「总预算 - 短期记忆」的剩余额度。
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.cognition import Cognition  # noqa: E402
from astrbot_plugin_ctm.ctm.commands import CtmCommands  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import PersonaMode, TopicAction  # noqa: E402
from astrbot_plugin_ctm.ctm.injection import InjectionBuilder  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.config import LongTermConfig  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.extractor import MemoryCandidate  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import (  # noqa: E402
    SIMILAR_MERGE_THRESHOLD,
    LongTermMemory,
    _char_overlap,
    _is_test_session,
)
from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore  # noqa: E402
from astrbot_plugin_ctm.ctm.memory_store import MemoryStore  # noqa: E402
from astrbot_plugin_ctm.ctm.relationship import RelationshipManager  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_judge import heuristic  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import TopicNode, TopicState  # noqa: E402


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


async def _async(value):
    return value


def _state(title: str = "周末去哪儿玩") -> TopicState:
    now = time.time()
    return TopicState(
        session_id="s1",
        stack=[TopicNode(topic_id=1, title=title, created_at=now, last_active_at=now)],
        current_topic=title,
    )


class ShortMessageContextTest(unittest.TestCase):
    """问题 3：短消息与最近消息重叠时判延续。"""

    def test_short_message_overlapping_recent_continues(self) -> None:
        result = heuristic(
            "DNS 报错怎么修",
            _state(),
            recent=["DNS 报错怎么修啊"],
            min_message_length=2,
            short_message_length=25,
        )
        self.assertFalse(result.needs_llm)
        self.assertEqual(result.verdict, "continue")

    def test_short_message_unrelated_to_everything_asks_llm(self) -> None:
        result = heuristic(
            "啊这什么",
            _state(),
            recent=["今天天气不错"],
            min_message_length=2,
            short_message_length=25,
        )
        self.assertTrue(result.needs_llm)


class SimilarMergeTest(unittest.TestCase):
    """问题 5：同义条目合并。"""

    def test_overlap_detects_near_duplicates(self) -> None:
        left = "已装 v0.4.2 + meme_manager 5.2.5"
        right = "助手环境已装 v0.4.2 与 meme_manager 5.2.5"
        self.assertGreaterEqual(_char_overlap(left, right), SIMILAR_MERGE_THRESHOLD)

    def test_near_duplicate_merges_into_one_row(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        job = {"platform_id": "test", "sender_id": "10001", "group_id": "", "session_id": "s1"}
        try:
            for content in (
                "已装 v0.4.2 + meme_manager 5.2.5",
                "助手环境已装 v0.4.2 与 meme_manager 5.2.5",
            ):
                manager._apply_candidate(  # noqa: SLF001
                    job,
                    MemoryCandidate(
                        scope="user",
                        kind="fact",
                        slot_key="",
                        content=content,
                        importance=0.8,
                        confidence=0.9,
                    ),
                )
            rows = store.list_scope("user", "test:10001", statuses=("active", "candidate"))
            self.assertEqual(len(rows), 1, "同义条目应合并而不是两条并存")
            self.assertEqual(int(rows[0]["evidence_count"]), 2)
        finally:
            store.close()
            tmp.cleanup()

    def test_different_facts_do_not_merge(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        job = {"platform_id": "test", "sender_id": "10001", "group_id": "", "session_id": "s1"}
        try:
            for content in ("用户喜欢喝美式咖啡", "用户住在杭州西湖区"):
                manager._apply_candidate(  # noqa: SLF001
                    job,
                    MemoryCandidate(
                        scope="user",
                        kind="fact",
                        slot_key="",
                        content=content,
                        importance=0.8,
                        confidence=0.9,
                    ),
                )
            rows = store.list_scope("user", "test:10001", statuses=("active", "candidate"))
            self.assertEqual(len(rows), 2)
        finally:
            store.close()
            tmp.cleanup()


class TestSessionPurgeTest(unittest.TestCase):
    """问题 8：测试会话识别 + 前缀清理。"""

    def test_is_test_session(self) -> None:
        self.assertTrue(_is_test_session("dsh_probe:friend:1"))
        self.assertTrue(_is_test_session("webchat:FriendMessage:dsh_test-1"))
        self.assertFalse(_is_test_session("webchat:FriendMessage:real-user"))

    def test_purge_sessions_by_prefix(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            for sid in ("probe:a", "probe:b", "real:c"):
                store.ensure_session(sid, "u")
                store.create_topic(sid, "话题")
                store.insert_turn_log(
                    turn_id=f"t-{sid}", session_id=sid, decision_json="{}", injected_tokens=0
                )
            counts = store.purge_sessions("probe:")
            self.assertEqual(counts["sessions"], 2)
            self.assertEqual(counts["topics"], 2)
            self.assertEqual(store.stats()["sessions"], 1)
            self.assertEqual(store.stats()["topics"], 1)
        finally:
            store.close()
            tmp.cleanup()


class WhyCommandTest(unittest.IsolatedAsyncioTestCase):
    """问题 9：/ctm why 回放判定原因。"""

    def test_decide_records_judge_fields(self) -> None:
        cfg = load_config({})
        builder = InjectionBuilder(cfg)
        cognition = Cognition(cfg, builder, SimpleNamespace())
        signal = SimpleNamespace(
            session_id="s1",
            text="DNS 报错怎么修",
            emotion_hint=SimpleNamespace(value="neutral"),
            emotion_score=0.0,
            sticky_hit=False,
        )
        verdict = SimpleNamespace(
            verdict="continue", source="heuristic", similarity=0.42, reason="字面重叠"
        )
        decision = cognition.decide(
            signal, _state(), [], SimpleNamespace(intimacy=0.5, tension=0.0), verdict=verdict
        )
        data = decision.to_dict()
        self.assertEqual(data["judge_verdict"], "continue")
        self.assertEqual(data["judge_source"], "heuristic")
        self.assertAlmostEqual(data["judge_similarity"], 0.42)

    async def test_why_command_reads_latest_turn_log(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            store.insert_turn_log(
                turn_id="t1",
                session_id="s1",
                decision_json=(
                    '{"topic_action":"continue","persona_mode":"daily",'
                    '"judge_verdict":"continue","judge_source":"heuristic",'
                    '"judge_similarity":0.42,"judge_reason":"字面重叠"}'
                ),
                injected_tokens=12,
            )
            commands = CtmCommands(SimpleNamespace(store=store))
            event = SimpleNamespace(unified_msg_origin="s1")
            text = await commands.why(event, [])
            self.assertIn("continue", text)
            self.assertIn("heuristic", text)
            self.assertIn("字面重叠", text)
        finally:
            store.close()
            tmp.cleanup()


class SharedBudgetTest(unittest.IsolatedAsyncioTestCase):
    """问题 11：长期记忆使用剩余预算。"""

    async def test_zero_budget_injects_nothing(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        await manager.start()
        try:
            manager.save(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                content="用户喜欢喝美式咖啡",
            )
            args = dict(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                query="咖啡",
            )
            self.assertIsNone(await manager.recall(**args, max_tokens=0))
            self.assertIsNotNone(await manager.recall(**args, max_tokens=800))
        finally:
            await manager.close()
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
