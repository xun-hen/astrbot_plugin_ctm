"""v0.6.0 改进项回归测试（纯标准库，不加载 AstrBot）。

覆盖：
- 问题 1：相似度改 containment，中文短句不再被长摘要稀释；
- 问题 2/5：配置类事实 fallback slot 覆盖（不两条并存）+ stale 通道；
- 问题 4：召回词面项按 `_`/驼峰切分标识符；
- 问题 6：情绪为 0 时不再落 episode；
- 问题 7：turn_logs 过期清理；
- 问题 10：摘要生成后回填截断标题。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.archiver import (  # noqa: E402
    ArchiveJob,
    Archiver,
    _backfill_title,
    _needs_title_backfill,
)
from astrbot_plugin_ctm.ctm.longterm.config import LongTermConfig  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.extractor import MemoryCandidate  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import (  # noqa: E402
    LongTermMemory,
    _fallback_slot,
    _looks_stale_fact,
)
from astrbot_plugin_ctm.ctm.longterm.retriever import Retriever, tokenize  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore  # noqa: E402
from astrbot_plugin_ctm.ctm.memory_store import MemoryStore  # noqa: E402
from astrbot_plugin_ctm.ctm.relationship import RelationshipManager  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_judge import (  # noqa: E402
    containment,
    heuristic,
    similarity,
)
from astrbot_plugin_ctm.ctm.topic_state import TopicNode, TopicState  # noqa: E402


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


class FakeProvider:
    def __init__(self, payload: str = "[]") -> None:
        self.payload = payload
        self.calls = 0

    async def text_chat(self, **kwargs):
        self.calls += 1
        return SimpleNamespaceStub(self.payload)


class SimpleNamespaceStub:
    def __init__(self, text: str) -> None:
        self.completion_text = text


async def _async(value):
    return value


class SimilarityTest(unittest.TestCase):
    """问题 1：containment 不被长摘要稀释。"""

    def test_containment_identical(self) -> None:
        self.assertEqual(containment("电路板设计", "电路板设计"), 1.0)

    def test_containment_beats_jaccard_on_short_vs_long(self) -> None:
        short = "DNS 解析失败"
        long = "AstrBot 的 QQ 平台掉线，报错 aiohttp DNS 解析失败，光猫断线"
        self.assertGreater(containment(short, long), similarity(short, long))
        self.assertGreater(containment(short, long), 0.5)

    def test_long_summary_does_not_dilute_continuation(self) -> None:
        state = TopicState(
            session_id="s1",
            stack=[
                TopicNode(
                    topic_id=1,
                    title="QQ挂了",
                    summary="AstrBot 的 QQ 平台掉线，报错 aiohttp DNS 解析失败，光猫断线导致 name resolution 失败",
                )
            ],
        )
        result = heuristic(
            "QQ 平台掉线",
            state,
            sim_continue=0.5,
            sim_new_topic=0.12,
            min_message_length=2,
        )
        self.assertFalse(result.needs_llm)
        self.assertEqual(result.verdict, "continue")


class FallbackSlotTest(unittest.TestCase):
    """问题 2/5：配置类事实 fallback slot。"""

    def test_fallback_slot(self) -> None:
        self.assertEqual(_fallback_slot("judge_min_message_length=6"), "judge_min_message_length")
        self.assertEqual(_fallback_slot("version: 0.4.2"), "version")
        self.assertEqual(_fallback_slot("用户喜欢猫"), "")

    def test_looks_stale_fact(self) -> None:
        self.assertTrue(_looks_stale_fact("judge_min_message_length=6"))
        self.assertTrue(_looks_stale_fact("已装 v0.4.2 与 meme_manager 5.2.5"))
        self.assertFalse(_looks_stale_fact("用户喜欢猫"))

    def test_same_config_key_overwrites_instead_of_stacking(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        cfg = LongTermConfig()
        manager = LongTermMemory(store, cfg, lambda _s: _async(None))
        job = {
            "platform_id": "test",
            "sender_id": "10001",
            "group_id": "",
            "session_id": "s1",
        }
        try:
            manager._apply_candidate(  # noqa: SLF001
                job,
                MemoryCandidate(
                    scope="user",
                    kind="fact",
                    slot_key="",
                    content="judge_min_message_length=6",
                    importance=0.8,
                    confidence=0.9,
                ),
            )
            manager._apply_candidate(  # noqa: SLF001
                job,
                MemoryCandidate(
                    scope="user",
                    kind="fact",
                    slot_key="",
                    content="judge_min_message_length=2",
                    importance=0.8,
                    confidence=0.9,
                ),
            )
            rows = store.list_scope("user", "test:10001", statuses=("active", "candidate"))
            self.assertEqual(len(rows), 1, "同键事实应覆盖而不是两条并存")
            self.assertIn("=2", rows[0]["content"])
            self.assertEqual(rows[0]["slot_key"], "judge_min_message_length")
        finally:
            store.close()
            tmp.cleanup()


class StaleChannelTest(unittest.IsolatedAsyncioTestCase):
    """问题 2：stale 通道 + 召回排除。"""

    async def test_mark_stale_excludes_from_recall(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        await manager.start()
        try:
            item = manager.save(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                content="judge_min_message_length=6",
                kind="fact",
            )
            self.assertIsNotNone(item)
            # 疑似过期事实应被列出来
            suspects = manager.list_stale_candidates(
                platform_id="test", sender_id="10001", group_id="", is_group=False
            )
            self.assertTrue(any(s["id"] == item["id"] for s in suspects))
            # 标 stale
            marked = manager.mark_stale(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                memory_id=str(item["id"]),
            )
            self.assertEqual(marked, 1)
            # 召回不再注入
            text = await manager.recall(
                session_id="test:friend:10001",
                platform_id="test",
                sender_id="10001",
                group_id="",
                is_group=False,
                query="judge",
            )
            self.assertIsNone(text)
        finally:
            await manager.close()
            store.close()
            tmp.cleanup()


class RetrieverTest(unittest.TestCase):
    """问题 4：标识符切分让词面项可用。"""

    def test_tokenize_splits_identifiers(self) -> None:
        tokens = tokenize("judge_min_message_length")
        for fragment in ("judge", "min", "message", "length"):
            self.assertIn(fragment, tokens)

    def test_tokenize_splits_camel_case(self) -> None:
        tokens = tokenize("minMessageLength")
        for fragment in ("min", "message", "length"):
            self.assertIn(fragment, tokens)

    def test_identifier_fact_recallable_by_fragment(self) -> None:
        now = time.time()
        row = {
            "kind": "fact",
            "slot_key": "",
            "content": "judge_min_message_length=2",
            "importance": 0.0,
            "updated_at": now - 60 * 86400,
        }
        result = Retriever(LongTermConfig()).select([row], query="judge", now=now)
        self.assertTrue(result.rows, "词面项切分后，query=judge 应能命中标识符事实")


class EpisodeSkipTest(unittest.IsolatedAsyncioTestCase):
    """问题 6：情绪为 0 时不落 episode。"""

    async def test_zero_emotion_writes_no_episode(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        cfg = load_config({})
        archiver = Archiver(
            store, MemoryStore(store, cfg.memory), RelationshipManager(store, cfg.relationship), cfg
        )
        job = ArchiveJob(
            turn_id="t1",
            session_id="s1",
            user_text="你答应我的",
            response_text="好的",
            topic_action="continue",
            persona_mode="daily",
            emotional_salience=0.0,
            sticky_hit=True,
            occurred_at=0.0,
        )
        result = await archiver._detect_episode(job)  # noqa: SLF001
        self.assertIsNone(result)
        self.assertFalse(store.fetch_memories("s1", ["episode"]))
        store.close()
        tmp.cleanup()


class TitleBackfillTest(unittest.TestCase):
    """问题 10：标题回填（含 Markdown 真实格式，防数据污染）。"""

    def test_needs_backfill(self) -> None:
        self.assertTrue(_needs_title_backfill("cat /etc/resolv …"))
        self.assertTrue(_needs_title_backfill(""))
        self.assertFalse(_needs_title_backfill("QQ 平台掉线排查"))

    def test_backfill_replaces_truncated_title(self) -> None:
        summary = "在解决什么：DNS 解析失败，nameserver 指向错误\n已确认的结论与参数：无"
        title = _backfill_title("cat /etc/resolv …", summary)
        self.assertNotEqual(title, "cat /etc/resolv …")
        self.assertIn("DNS", title)

    def test_backfill_keeps_good_title(self) -> None:
        self.assertEqual(_backfill_title("QQ 平台掉线排查", "在解决什么：x"), "QQ 平台掉线排查")

    def test_backfill_handles_markdown_bold_heading_on_own_line(self) -> None:
        # 真实模型输出：`**在解决什么**` 独占一行，正文在下一行。
        summary = (
            "**在解决什么**\n"
            "用户发来「？」，要求查看之前的消息。\n"
            "**已确认的结论与参数**\n"
            "光猫断线导致 DNS 解析失败。"
        )
        title = _backfill_title("冷脸萌平常的时候 ᗜ - ᗜ 冷…", summary)
        self.assertNotIn("**", title)
        self.assertIn("用户发来", title)

    def test_backfill_handles_markdown_bold_heading_inline(self) -> None:
        # 真实模型输出：`**在解决什么**：睡前闲聊中…` 内容跟在标题行。
        summary = "**在解决什么**：睡前闲聊中用户刷到黄仁勋新闻\n**已确认的结论与参数**：无"
        title = _backfill_title("https //nvidiane…", summary)
        self.assertNotIn("**", title)
        self.assertNotIn("在解决什么", title)
        self.assertTrue(title.startswith("睡前闲聊"))

    def test_backfill_result_does_not_end_with_ellipsis(self) -> None:
        # 回填产物不能再以 … 结尾，否则下一轮又被判「需要回填」反复重写。
        summary = "在解决什么：这是一个相当长的在解决什么段落内容\n已确认的结论与参数：无"
        title = _backfill_title("旧标题…", summary)
        self.assertFalse(title.endswith("…"))
        self.assertFalse(_needs_title_backfill(title))


class TurnLogsRotationTest(unittest.TestCase):
    """问题 7：turn_logs 过期清理 + 问题 3：清理时间持久化。"""

    def test_purge_turn_logs(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            store.insert_turn_log(turn_id="a", session_id="s1", decision_json="{}", injected_tokens=0)
            store.insert_turn_log(turn_id="b", session_id="s1", decision_json="{}", injected_tokens=0)
            self.assertEqual(store.stats()["turn_logs"], 2)
            deleted = store.purge_turn_logs(time.time() + 10)
            self.assertEqual(deleted, 2)
            self.assertEqual(store.stats()["turn_logs"], 0)
        finally:
            store.close()
            tmp.cleanup()

    def test_plugin_meta_roundtrip(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            self.assertIsNone(store.get_meta("k", None))
            store.set_meta("k", 123.5)
            self.assertEqual(store.get_meta("k"), 123.5)
            # 覆盖写
            store.set_meta("k", "abc")
            self.assertEqual(store.get_meta("k"), "abc")
        finally:
            store.close()
            tmp.cleanup()


class TurnLogsPurgePersistTest(unittest.IsolatedAsyncioTestCase):
    """问题 3：_log_turn 把上次清理时间持久化到 plugin_meta。"""

    async def test_log_turn_persists_last_purge_at(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        cfg = load_config({})
        archiver = Archiver(
            store, MemoryStore(store, cfg.memory), RelationshipManager(store, cfg.relationship), cfg
        )
        job = ArchiveJob(
            turn_id="t1",
            session_id="s1",
            user_text="hi",
            response_text="ok",
            topic_action="continue",
            persona_mode="daily",
            emotional_salience=0.0,
            sticky_hit=False,
            occurred_at=time.time(),
        )
        try:
            self.assertIsNone(store.get_meta("turn_logs_last_purge_at", None))
            await archiver._log_turn(job)  # noqa: SLF001
            self.assertIsNotNone(store.get_meta("turn_logs_last_purge_at", None))
        finally:
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
