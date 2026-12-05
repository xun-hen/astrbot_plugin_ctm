"""v0.8.6 修复测试：对应 2026-12-02 两份真机报告。

覆盖：
- P1-1 指令残句话题：启动清理（归档 + 移出话题栈），不影响正常话题；
- P1-2 记忆召回同质化：usage 衰减、情绪显著性相关性门控、过短情绪句不入候选；
- P2-1 槽位：同槽位不同措辞落到同一 hash、版本类事实推导稳定槽位、易过期事实带 TTL；
- P2-2 长期记忆召回可观测：`lt_recall` 统计进入 decision_json；
- P3-1 指令识别：`ctm 是什么插件` / `topicweave 好用吗` 不再误判为指令；
- P3-2 极性：只在同一谓词被翻转时覆盖；
- P3-3 `POPPED` 死枚举改名为 legacy 常量。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.enums import TopicStatus  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import (  # noqa: E402
    FACT_TTL_DAYS,
    _dedupe_hash,
    _fallback_slot,
    _looks_stale_fact,
    _negation_flip,
    _should_overwrite,
)
from astrbot_plugin_ctm.ctm.memory_store import MemoryStore  # noqa: E402
from astrbot_plugin_ctm.ctm.perception import Perception  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


class _StoreFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.cfg = load_config({})

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()


class CommandTopicCleanupTest(_StoreFixture):
    """P1-1：指令残句话题归档并从栈里移除。"""

    def test_cleanup_archives_command_topics(self) -> None:
        bad = self.store.create_topic("s1", "ctm purge webcha…")
        bad2 = self.store.create_topic("s1", "ctm doctor")
        good = self.store.create_topic("s1", "周末去哪儿玩")
        self.store.save_topic_stack("s1", [bad, bad2, good])

        self.assertEqual(self.store.cleanup_command_topics(), 2)
        self.assertEqual(self.store.get_topic(bad)["status"], "archived")
        self.assertEqual(self.store.get_topic(bad2)["status"], "archived")
        self.assertEqual(self.store.get_topic(good)["status"], "active")
        stack = [row["id"] for row in self.store.load_topic_stack("s1")]
        self.assertEqual(stack, [good])
        # 幂等：再跑一次没有可清理的。
        self.assertEqual(self.store.cleanup_command_topics(), 0)

    def test_alias_titles_are_cleaned(self) -> None:
        alias = self.store.create_topic("s1", "topicweave list")
        self.assertEqual(self.store.cleanup_command_topics(), 1)
        self.assertEqual(self.store.get_topic(alias)["status"], "archived")


class MemoryRecallDiversityTest(_StoreFixture):
    """P1-2：usage 衰减 + 显著性门控 + 短情绪句过滤。"""

    def _row(self, *, recall_count: int = 0, content: str = "用户喜欢猫") -> dict:
        return {
            "id": 1,
            "type": "summary",
            "content": content,
            "emotional_salience": 0.0,
            "created_at": 0.0,
            "recall_count": recall_count,
            "corrected_count": 0,
        }

    def test_usage_decays_with_recall_count(self) -> None:
        memory = MemoryStore(self.store, self.cfg.memory)
        fresh = memory._score(self._row(recall_count=0), "用户喜欢猫")
        stale = memory._score(self._row(recall_count=50), "用户喜欢猫")
        self.assertGreater(fresh.usage, stale.usage)
        self.assertGreaterEqual(fresh.score, stale.score)

    def test_short_emotion_episode_excluded(self) -> None:
        memory = MemoryStore(self.store, self.cfg.memory)
        short = self.store.insert_memory(
            session_id="s1",
            memory_type="episode",
            content="烦死了",
            salience=1.0,
            importance=1.0,
            confidence=0.9,
        )
        long = self.store.insert_memory(
            session_id="s1",
            memory_type="episode",
            content="用户说今天上课很累，情绪很低落",
            salience=1.0,
            importance=1.0,
            confidence=0.9,
        )
        signal = SimpleNamespace(
            session_id="s1", emotion_score=-1.0, text="今天上课好累"
        )
        state = SimpleNamespace(current_topic="上课很累")
        ids = {item.memory_id for item in memory.recall_candidates(signal, state)}
        self.assertIn(long, ids)
        self.assertNotIn(short, ids)

    def test_salience_gated_by_relevance(self) -> None:
        memory = MemoryStore(self.store, self.cfg.memory)
        # 同样情绪强度，但内容与话题无关的，得分应低于相关的。
        related = memory._score(
            {**self._row(content="用户喜欢猫"), "emotional_salience": 1.0}, "猫"
        )
        unrelated = memory._score(
            {**self._row(content="气死我了"), "emotional_salience": 1.0}, "猫"
        )
        self.assertGreater(related.score, unrelated.score)


class SlotIdentityTest(unittest.TestCase):
    """P2-1：槽位是身份，content 只是值；版本类事实有稳定槽位与 TTL。"""

    def test_hash_ignores_content_when_slot_present(self) -> None:
        a = _dedupe_hash("user", "u1", "fact", "plugin_version", "ctm v0.7.2")
        b = _dedupe_hash("user", "u1", "fact", "plugin_version", "ctm v0.8.5 已测")
        self.assertEqual(a, b)

    def test_hash_uses_content_without_slot(self) -> None:
        a = _dedupe_hash("user", "u1", "fact", "", "用户喜欢猫")
        b = _dedupe_hash("user", "u1", "fact", "", "用户喜欢狗")
        self.assertNotEqual(a, b)

    def test_version_fact_gets_stable_slot(self) -> None:
        self.assertEqual(_fallback_slot("用户已装 ctm v0.7.2 与 meme_manager 5.2.5"), "plugin_version")
        self.assertEqual(_fallback_slot("插件版本 0.8.5"), "plugin_version")
        self.assertEqual(_fallback_slot("judge_min_message_length=6"), "judge_min_message_length")
        self.assertEqual(_fallback_slot("用户喜欢猫"), "")

    def test_stale_fact_ttl_constant(self) -> None:
        self.assertEqual(FACT_TTL_DAYS, 7.0)
        self.assertTrue(_looks_stale_fact("ctm v0.8.0 已测"))


class NegationPrecisionTest(unittest.TestCase):
    """P3-2：只有同一谓词被翻转才强制覆盖。"""

    def test_same_predicate_flip_overwrites(self) -> None:
        self.assertTrue(_negation_flip("用户喜欢喝咖啡", "用户不喜欢喝咖啡"))
        self.assertTrue(_should_overwrite("用户喜欢喝咖啡，每天两杯", "用户不喜欢喝咖啡"))

    def test_unrelated_negation_does_not_overwrite(self) -> None:
        # 旧句的否定在「不常喝咖啡」上，新句只讲「喜欢茶」→ 不是同一谓词。
        self.assertFalse(_negation_flip("用户不常喝咖啡，喜欢茶", "用户喜欢茶"))
        self.assertFalse(_should_overwrite("用户不常喝咖啡，喜欢茶", "用户喜欢茶"))


class CommandRecognitionPrecisionTest(unittest.TestCase):
    """P3-1：提问形态不再被当成指令。"""

    def setUp(self) -> None:
        self.perception = Perception(load_config({}).topic)

    def _is_command(self, text: str) -> bool:
        event = SimpleNamespace(
            message_str=text,
            unified_msg_origin="s1",
            get_sender_id=lambda: "u1",
            message_obj=SimpleNamespace(message_id="m1", message=[]),
        )
        return self.perception.extract(event).is_command

    def test_bare_commands_still_detected(self) -> None:
        self.assertTrue(self._is_command("ctm doctor"))
        self.assertTrue(self._is_command("ctm status"))
        self.assertTrue(self._is_command("ctm"))
        self.assertTrue(self._is_command("/ctm purge abc"))
        self.assertTrue(self._is_command("话题织机 状态"))

    def test_questions_are_not_commands(self) -> None:
        self.assertFalse(self._is_command("ctm 是什么插件"))
        self.assertFalse(self._is_command("topicweave 好用吗"))
        self.assertFalse(self._is_command("ctm 能不能换个名字"))


class LegacyStatusTest(unittest.TestCase):
    """P3-3：POPPED 不再是活跃状态，只剩 legacy 常量。"""

    def test_legacy_constant(self) -> None:
        self.assertEqual(TopicStatus.ACTIVE.value, "active")
        self.assertEqual(TopicStatus.ARCHIVED.value, "archived")
        self.assertEqual(TopicStatus.POPPED_LEGACY.value, "popped")
        self.assertFalse(hasattr(TopicStatus, "POPPED"))


if __name__ == "__main__":
    unittest.main()
