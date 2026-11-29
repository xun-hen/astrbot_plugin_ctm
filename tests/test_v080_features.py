"""v0.8.0 功能测试（补齐清单 A 段）。

覆盖：
- 长话题分块摘要（`_split_chunks` / `_generate_summary` / `build_merge_prompt`）；
- 记忆适配器：SQLite 基准实现、外部后端发现与调用、工厂回退。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import AdapterConfig, load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.adapters import (  # noqa: E402
    LivingMemoryAdapter,
    SQLiteAdapter,
    build_adapter,
    create_adapter,
)
from astrbot_plugin_ctm.ctm.archiver import (  # noqa: E402
    SUMMARY_CHUNK_CHARS,
    ArchiveJob,
    Archiver,
    _split_chunks,
    build_merge_prompt,
)
from astrbot_plugin_ctm.ctm.memory_store import MemoryStore  # noqa: E402
from astrbot_plugin_ctm.ctm.relationship import RelationshipManager  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import (  # noqa: E402
    TopicNode,
    TopicState,
    TopicStateMachine,
)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


def _long_transcript(chars: int = SUMMARY_CHUNK_CHARS * 2 + 500) -> str:
    lines = []
    index = 0
    while sum(len(line) + 1 for line in lines) < chars:
        lines.append(f"用户：第{index}句，聊的是 /etc/resolv.conf 与 DNS 解析")
        lines.append(f"助手：收到第{index}句")
        index += 1
    return "\n".join(lines)


class ChunkedSummaryTest(unittest.IsolatedAsyncioTestCase):
    """长对话分块摘要后合并。"""

    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.cfg = load_config({})
        self.memory = MemoryStore(self.store, self.cfg.memory)
        self.relationship = RelationshipManager(self.store, self.cfg.relationship)
        self.topic_id = self.store.create_topic("s1", "长话题")

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_split_chunks(self) -> None:
        self.assertEqual(_split_chunks("短"), ["短"])
        chunks = _split_chunks("x" * (SUMMARY_CHUNK_CHARS * 2 + 1))
        self.assertEqual(len(chunks), 3)

    def test_build_merge_prompt_contains_partials(self) -> None:
        prompt = build_merge_prompt("标题", ["片段甲", "片段乙"])
        self.assertIn("合并成", prompt)
        self.assertIn("片段甲", prompt)
        self.assertIn("片段乙", prompt)

    async def test_long_transcript_is_chunked_and_merged(self) -> None:
        seen: list[str] = []

        async def summarizer(prompt: str, session_id: str = "") -> str:
            seen.append(prompt)
            if "请合并成" in prompt:
                return "在解决什么：合并后的长话题\n已确认的结论与参数：无\n未完成事项：无\n踩过的坑：无"
            return "在解决什么：片段摘要片段摘要片段摘要\n已确认的结论与参数：无"

        archiver = Archiver(
            self.store, self.memory, self.relationship, self.cfg, summarizer=summarizer
        )
        job = ArchiveJob(
            turn_id="t1",
            session_id="s1",
            user_text="tail",
            response_text="ok",
            topic_action="soft_boundary",
            persona_mode="daily",
            emotional_salience=0.0,
            sticky_hit=False,
            occurred_at=0.0,
            old_topic_id=self.topic_id,
            topic_transcript=_long_transcript(),
        )
        await archiver._summarize_topic(job)  # noqa: SLF001
        # 至少两个分块 prompt + 一个合并 prompt
        self.assertGreaterEqual(len(seen), 3)
        self.assertTrue(any("请合并成" in prompt for prompt in seen))
        summary = self.store.get_topic(self.topic_id)["summary"]
        self.assertIn("合并后的长话题", summary)

    async def test_short_transcript_single_call(self) -> None:
        seen: list[str] = []

        async def summarizer(prompt: str, session_id: str = "") -> str:
            seen.append(prompt)
            return "在解决什么：短摘要\n已确认的结论与参数：无\n未完成事项：无\n踩过的坑：无"

        archiver = Archiver(
            self.store, self.memory, self.relationship, self.cfg, summarizer=summarizer
        )
        job = ArchiveJob(
            turn_id="t1",
            session_id="s1",
            user_text="u",
            response_text="ok",
            topic_action="soft_boundary",
            persona_mode="daily",
            emotional_salience=0.0,
            sticky_hit=False,
            occurred_at=0.0,
            old_topic_id=self.topic_id,
            topic_transcript="用户：一句话\n助手：好的",
        )
        await archiver._summarize_topic(job)  # noqa: SLF001
        self.assertEqual(len(seen), 1)
        self.assertNotIn("请合并成", seen[0])


class _FakeLivingMemory:
    def __init__(self) -> None:
        self.saved: list[str] = []

    async def memorize_long_term_memory(self, text: str) -> None:
        self.saved.append(text)

    async def recall_long_term_memory(self, query: str, limit: int = 5):
        return [{"id": 7, "type": "summary", "content": f"命中:{query}"}]


class _FakeContext:
    def __init__(self, stars: list) -> None:
        self._stars = stars

    def get_all_stars(self) -> list:
        return self._stars


def _meta(name: str, instance) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        root_dir_name=name,
        module_path=f"data.plugins.{name}.main",
        activated=True,
        star_cls=instance,
        module=None,
    )


class AdapterTest(unittest.IsolatedAsyncioTestCase):
    """记忆适配器。"""

    async def test_sqlite_adapter_roundtrip(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            adapter = SQLiteAdapter(store)
            await adapter.save_summary("s1", "话题", "摘要正文", {"turn_id": "t1"})
            rows = store.fetch_memories("s1", ["summary"])
            self.assertTrue(rows)
            items = await adapter.recall("s1", "查询", 5)
            self.assertTrue(items)
            self.assertTrue(await adapter.health())
        finally:
            store.close()
            tmp.cleanup()

    async def test_living_memory_with_fake_plugin(self) -> None:
        fake = _FakeLivingMemory()
        adapter = LivingMemoryAdapter(_FakeContext([_meta("astrbot_plugin_living_memory", fake)]))
        await adapter.save_summary("s1", "话题", "摘要正文")
        self.assertEqual(len(fake.saved), 1)
        items = await adapter.recall("s1", "DNS", 3)
        self.assertEqual(len(items), 1)
        self.assertIn("DNS", items[0].content)
        self.assertTrue(await adapter.health())

    async def test_living_memory_missing_plugin_unavailable(self) -> None:
        from astrbot_plugin_ctm.ctm.adapters.base import AdapterUnavailable

        adapter = LivingMemoryAdapter(_FakeContext([]))
        with self.assertRaises(AdapterUnavailable):
            await adapter.save_summary("s1", "话题", "摘要")
        self.assertFalse(await adapter.health())

    async def test_factory_falls_back_to_sqlite(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            cfg = AdapterConfig(backend="living_memory")
            adapter = await create_adapter(cfg, store, context=None)
            self.assertEqual(adapter.name, "sqlite")
            self.assertEqual(build_adapter(cfg, store, context=None).name, "living_memory")
        finally:
            store.close()
            tmp.cleanup()

    async def test_factory_uses_healthy_external(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            fake = _FakeLivingMemory()
            context = _FakeContext([_meta("astrbot_plugin_living_memory", fake)])
            adapter = await create_adapter(
                AdapterConfig(backend="living_memory"), store, context=context
            )
            self.assertEqual(adapter.name, "living_memory")
        finally:
            store.close()
            tmp.cleanup()


class BacktrackTest(unittest.TestCase):
    """回溯接线：说回更早的话题 → 弹栈恢复。"""

    def test_pop_back_restores_earlier_topic(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            cfg = load_config({})
            sm = TopicStateMachine(store, cfg.topic)
            earlier = store.create_topic("s1", "DNS 解析失败排查")
            store.update_topic(
                earlier, summary="用户排查 DNS 解析失败，查看 /etc/resolv.conf"
            )
            current = store.create_topic("s1", "周末去哪儿玩")
            store.update_topic(current, summary="周末出行计划")
            state = TopicState(
                session_id="s1",
                stack=[
                    TopicNode(topic_id=earlier, title="DNS 解析失败排查"),
                    TopicNode(topic_id=current, title="周末去哪儿玩"),
                ],
                current_topic="周末去哪儿玩",
                turns_since_switch=3,
            )
            signal = SimpleNamespace(
                text="DNS 解析失败怎么办", is_command=False, length=9, sticky_hit=False
            )
            self.assertTrue(sm.should_pop_back(signal, state))
            sm.pop_to_previous(signal, state)
            self.assertEqual(state.current_topic, "DNS 解析失败排查")
            self.assertEqual(len(state.stack), 1)
        finally:
            store.close()
            tmp.cleanup()

    def test_unrelated_message_does_not_pop(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            cfg = load_config({})
            sm = TopicStateMachine(store, cfg.topic)
            earlier = store.create_topic("s1", "DNS 解析失败排查")
            store.update_topic(earlier, summary="查看 /etc/resolv.conf")
            current = store.create_topic("s1", "周末去哪儿玩")
            store.update_topic(current, summary="周末出行计划")
            state = TopicState(
                session_id="s1",
                stack=[
                    TopicNode(topic_id=earlier, title="DNS 解析失败排查"),
                    TopicNode(topic_id=current, title="周末去哪儿玩"),
                ],
                current_topic="周末去哪儿玩",
                turns_since_switch=3,
            )
            signal = SimpleNamespace(
                text="今天晚饭吃什么好呢", is_command=False, length=9, sticky_hit=False
            )
            self.assertFalse(sm.should_pop_back(signal, state))
        finally:
            store.close()
            tmp.cleanup()


class BoundedCacheTest(unittest.TestCase):
    """会话级缓存上限（LRU）。"""

    def test_bounded_put_evicts_oldest(self) -> None:
        from astrbot_plugin_ctm.ctm.bounded import bounded_put

        data: dict[int, int] = {}
        for index in range(10):
            bounded_put(data, index, index, limit=3)
        self.assertEqual(len(data), 3)
        self.assertNotIn(0, data)
        self.assertIn(9, data)

    def test_bounded_add_keeps_limit(self) -> None:
        from astrbot_plugin_ctm.ctm.bounded import bounded_add

        items: set[int] = set()
        for index in range(10):
            bounded_add(items, index, limit=3)
        self.assertEqual(len(items), 3)


if __name__ == "__main__":
    unittest.main()
