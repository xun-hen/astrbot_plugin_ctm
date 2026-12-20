"""2026-12-08 问题报告的回归测试：召回去重/usage 负反馈/槽位取最新/可观测。

覆盖报告：
* 问题 1：注入同质化（近重复去重、usage 负反馈、探索位）；
* 问题 2：版本事实冲突（同槽位取最新）；
* 问题 3：召回可观测（hits / ids / scores / cut）；
* 问题 5：标题回填幂等（不反复重写）。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm.archiver import backfill_dirty_titles  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.config import LongTermConfig  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.retriever import (  # noqa: E402
    EXPLORE_MIN_SCORE,
    NEAR_DUP_THRESHOLD,
    Retriever,
    _overlap,
)
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402

NOW = 1_800_000_000.0


def row(
    item_id: str,
    content: str,
    *,
    kind: str = "fact",
    slot: str = "",
    importance: float = 0.6,
    updated_at: float = NOW,
    use_count: int = 0,
    last_used_at: float | None = None,
) -> dict:
    """构造一条 lt_memories 形状的行。"""
    return {
        "id": item_id,
        "kind": kind,
        "slot_key": slot,
        "content": content,
        "importance": importance,
        "confidence": 0.8,
        "status": "active",
        "updated_at": updated_at,
        "created_at": updated_at,
        "use_count": use_count,
        "last_used_at": last_used_at,
        "expires_at": None,
    }


def cfg(**overrides) -> LongTermConfig:
    base = dict(
        recall_max_items=6,
        recall_max_tokens=2000,
        recall_min_score=0.0,
    )
    base.update(overrides)
    return LongTermConfig(**base)


class RetrieverDedupTest(unittest.TestCase):
    def test_near_duplicate_dropped(self) -> None:
        retriever = Retriever(cfg())
        text = "明天下午三点开会讨论预算和排期"
        result = retriever.select(
            [
                row("a", text, importance=0.8),
                row("b", text + "。", importance=0.7),
            ],
            query="明天开会",
            now=NOW,
        )
        self.assertEqual([r["id"] for r in result.rows], ["a"])
        self.assertIn("near_dup", {item["reason"] for item in result.dropped})
        self.assertGreaterEqual(_overlap(text, text + "。"), NEAR_DUP_THRESHOLD)

    def test_distinct_items_both_kept(self) -> None:
        retriever = Retriever(cfg())
        result = retriever.select(
            [
                row("a", "明天下午三点开会讨论预算"),
                row("b", "英语考试词汇量不足，需要背单词"),
            ],
            query="开会 单词",
            now=NOW,
        )
        self.assertEqual(len(result.rows), 2)

    def test_slot_conflict_keeps_newest(self) -> None:
        retriever = Retriever(cfg())
        result = retriever.select(
            [
                row("old", "插件版本 0.8.6", slot="plugin_version", updated_at=NOW - 7200),
                row("new", "插件版本 0.9.0-preview.4", slot="plugin_version", updated_at=NOW),
            ],
            query="插件版本",
            now=NOW,
        )
        self.assertEqual([r["id"] for r in result.rows], ["new"])
        self.assertIn("slot_conflict", {item["reason"] for item in result.dropped})


class RetrieverUsageTest(unittest.TestCase):
    def test_usage_feedback_lowers_score(self) -> None:
        retriever = Retriever(cfg())
        query_tokens = {"插件", "版本"}
        fresh = retriever.score(
            row("a", "插件版本 0.9.0", use_count=0), query_tokens=query_tokens, now=NOW
        )
        used = retriever.score(
            row("b", "插件版本 0.9.0", use_count=8, last_used_at=NOW),
            query_tokens=query_tokens,
            now=NOW,
        )
        self.assertGreater(fresh, used)

    def test_exploration_swaps_in_unused_candidate(self) -> None:
        retriever = Retriever(cfg(recall_max_items=2, recall_max_tokens=500))
        rows = [
            row("a", "用户最近在调试插件聚合问题", use_count=3, last_used_at=NOW),
            row("b", "用户最近在调试插件召回问题", use_count=2, last_used_at=NOW),
            row(
                "c",
                "用户准备周末去看展览",
                importance=0.5,
                updated_at=NOW - 86400,
                use_count=0,
            ),
        ]
        result = retriever.select(rows, query="插件", now=NOW)
        self.assertTrue(result.explored, result.dropped)
        self.assertIn("c", [r["id"] for r in result.rows])
        self.assertIn("explore_rotate", {item["reason"] for item in result.dropped})
        self.assertGreaterEqual(result.scores[-1] if result.scores else 0, 0.0)
        self.assertGreaterEqual(EXPLORE_MIN_SCORE, 0.0)


class RetrieverObservabilityTest(unittest.TestCase):
    def test_result_carries_hits_scores_dropped(self) -> None:
        retriever = Retriever(cfg(recall_max_items=1))
        result = retriever.select(
            [
                row("a", "用户喜欢喝无糖咖啡", importance=0.9),
                row("b", "用户住在杭州", importance=0.5),
            ],
            query="咖啡",
            now=NOW,
        )
        self.assertEqual(result.hits, 2)
        self.assertEqual(len(result.scores), len(result.rows))
        self.assertTrue(result.dropped)
        self.assertIn("max_items", {item["reason"] for item in result.dropped})

    def test_format_item_has_timestamp(self) -> None:
        text = Retriever.format_item(row("a", "用户住在杭州"))
        self.assertIn("since ", text)
        self.assertRegex(text, r"\d{4}-\d{2}-\d{2}")


class RecallStatsTest(unittest.IsolatedAsyncioTestCase):
    """问题 3：召回快照必须带 hits / ids / scores / usage / cut。"""

    async def test_last_recall_snapshot(self) -> None:
        from astrbot_plugin_ctm.ctm.longterm.manager import LongTermMemory
        from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()

        async def _no_provider(_session):
            return None

        manager = LongTermMemory(store, LongTermConfig(), _no_provider)
        await manager.start()
        try:
            manager.save(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                content="用户住在杭州",
                kind="fact",
                slot_key="city",
            )
            manager.save(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                content="用户喜欢喝无糖咖啡",
                kind="preference",
            )
            text = await manager.recall(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                query="杭州 咖啡",
            )
            self.assertIsNotNone(text)
            snap = manager.last_recall
            self.assertIsInstance(snap, dict)
            for key in ("hits", "injected", "ids", "scores", "usage", "cut", "explored"):
                self.assertIn(key, snap)
            self.assertGreaterEqual(snap["injected"], 1)
            self.assertEqual(len(snap["ids"]), snap["injected"])
            self.assertEqual(len(snap["scores"]), snap["injected"])
        finally:
            await manager.close()
            store.close()
            tmp.cleanup()


class BackfillIdempotentTest(unittest.TestCase):
    def test_backfill_does_not_rewrite_twice(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            topic_id = store.create_topic("t:Friend:u1", "cat /etc/resolv …")
            store.update_topic(
                topic_id,
                summary="**在解决什么**\nDNS 解析异常排查与修复",
            )
            first = backfill_dirty_titles(store)
            second = backfill_dirty_titles(store)
            self.assertEqual(first, 1)
            self.assertEqual(second, 0, "回填必须幂等，不能每次启动都重写")
            topic = store.get_topic(topic_id)
            self.assertFalse(str(topic["title"]).endswith("…"))
            self.assertIn("DNS", str(topic["title"]))
        finally:
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
