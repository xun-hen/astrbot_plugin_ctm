"""长期记忆：事件记忆转正、历史候选回填、回顾查询与抽取提示。"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import LongTermConfig  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.extractor import (  # noqa: E402
    MemoryCandidate,
    build_prompt,
)
from astrbot_plugin_ctm.ctm.longterm.manager import (  # noqa: E402
    _REVIEW_QUERY_RE,
    LongTermMemory,
)
from astrbot_plugin_ctm.ctm.longterm.retriever import Retriever  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore  # noqa: E402


class EventMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LongTermStore(Path(self.tmp.name) / "lt.db")
        self.store.init()
        self.manager = LongTermMemory(
            self.store, LongTermConfig(), lambda _s: None
        )
        self.job = {
            "platform_id": "test",
            "sender_id": "10001",
            "group_id": "",
            "session_id": "s1",
        }

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _candidate(self, kind: str, content: str, confidence: float = 0.65) -> MemoryCandidate:
        return MemoryCandidate(
            scope="user",
            kind=kind,
            slot_key="",
            content=content,
            importance=0.6,
            confidence=confidence,
        )

    def test_event_promotes_below_general_threshold(self) -> None:
        self.manager._apply_candidate(  # noqa: SLF001
            self.job,
            self._candidate("event", "12月20日第一次去看了现场演出", 0.65),
        )
        rows = self.store.list_scope("user", "test:10001")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "active")

    def test_fact_still_candidate_below_general_threshold(self) -> None:
        self.manager._apply_candidate(  # noqa: SLF001
            self.job, self._candidate("fact", "用户最近在用某编辑器", 0.65)
        )
        rows = self.store.list_scope(
            "user", "test:10001", statuses=("active", "candidate")
        )
        self.assertEqual(rows[0]["status"], "candidate")

    def test_backfill_promotes_existing_candidate_events(self) -> None:
        old_event = self.store.insert(
            {
                "id": "old-event",
                "scope_type": "user",
                "scope_id": "test:10001",
                "platform_id": "test",
                "source_session": "s1",
                "kind": "event",
                "slot_key": None,
                "content": "12月10日模拟考失利但后来慢慢调整好了",
                "importance": 0.6,
                "confidence": 0.62,
                "status": "candidate",
                "source": "auto",
                "dedupe_hash": "h1",
                "evidence_count": 1,
                "use_count": 0,
                "created_at": time.time() - 86400 * 10,
                "updated_at": time.time() - 86400 * 10,
                "last_used_at": None,
                "expires_at": None,
            }
        )
        old_ts = old_event["updated_at"]
        self.assertEqual(self.manager.promote_candidate_events(), 1)
        rows = self.store.list_scope("user", "test:10001")
        self.assertEqual(rows[0]["status"], "active")
        # 事件发生时间不能被改成今天
        self.assertAlmostEqual(rows[0]["updated_at"], old_ts, places=3)
        self.assertEqual(self.manager.promote_candidate_events(), 0)

    def test_review_query_matches(self) -> None:
        self.assertTrue(_REVIEW_QUERY_RE.search("帮我写一份年度总结，今年印象深的事"))
        self.assertTrue(_REVIEW_QUERY_RE.search("回顾一下这一年"))
        self.assertTrue(_REVIEW_QUERY_RE.search("你的长期记忆里都有些什么"))
        self.assertTrue(_REVIEW_QUERY_RE.search("具体发生过什么事"))
        self.assertFalse(_REVIEW_QUERY_RE.search("明天吃什么"))
        self.assertTrue(_REVIEW_QUERY_RE.search("year-end review"))

    def test_review_mode_boosts_old_event(self) -> None:
        now = time.time()
        old = now - 200 * 86400
        rows = [
            {
                "id": "e1",
                "kind": "event",
                "slot_key": "",
                "content": "夏天一起去了海边",
                "importance": 0.4,
                "updated_at": old,
                "use_count": 0,
                "last_used_at": None,
            },
            {
                "id": "f1",
                "kind": "fact",
                "slot_key": "",
                "content": "用户喜欢无糖咖啡",
                "importance": 0.4,
                "updated_at": old,
                "use_count": 0,
                "last_used_at": None,
            },
        ]
        retriever = Retriever(LongTermConfig())
        normal = retriever.select(rows, query="回顾一下", now=now)
        review = retriever.select(
            rows, query="回顾一下", now=now, review_mode=True
        )
        self.assertNotIn("e1", [r["id"] for r in normal.rows])
        self.assertIn("e1", [r["id"] for r in review.rows])


class ExtractPromptTest(unittest.TestCase):
    def test_prompt_mentions_events_and_date(self) -> None:
        system_prompt, user_prompt = build_prompt(
            dialogue="",
            user_text="今天考试终于结束了",
            assistant_text="辛苦了",
            max_candidates=5,
        )
        self.assertIn("one-off", system_prompt)
        self.assertIn("event", system_prompt)
        self.assertIn("Current date:", user_prompt)


if __name__ == "__main__":
    unittest.main()
