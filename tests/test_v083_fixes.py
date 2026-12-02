"""v0.8.0-preview.3 修复测试（对应真机测试报告 B1/B2/B3 与 P3）。

覆盖：
- B1 话题栈上限：软切压栈到上限后丢弃最早节点，`load()` 对旧长栈截断；
- B2 `popped` 死状态：弹栈改标 `archived`、旧库迁移 `popped → archived`、
  `list_topics()` 默认对旧数据仍可见；
- B3 弹栈返回被弹节点列表（调用方按需归档）；
- P3-2 去前缀指令识别（`ctm doctor` 不再建话题）；
- P3-1 否定极性翻转必须覆盖旧记忆；
- 自检：话题栈超上限时 `[!!]` 告警。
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
from astrbot_plugin_ctm.ctm import selfcheck  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import _should_overwrite  # noqa: E402
from astrbot_plugin_ctm.ctm.perception import Perception  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import (  # noqa: E402
    TOPIC_STACK_LIMIT,
    TopicNode,
    TopicState,
    TopicStateMachine,
)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


def _signal(text: str, **overrides) -> SimpleNamespace:
    base = {"text": text, "is_command": False, "length": len(text), "sticky_hit": False}
    base.update(overrides)
    return SimpleNamespace(**base)


class _StoreFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.cfg = load_config({})
        self.sm = TopicStateMachine(self.store, self.cfg.topic)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()


class StackLimitTest(_StoreFixture):
    """B1：软切只压栈 → 栈必须被截断。"""

    def test_soft_boundary_keeps_stack_bounded(self) -> None:
        state = TopicState(session_id="s1")
        # 连续软切 12 次：栈里只应保留最近 TOPIC_STACK_LIMIT 个话题。
        for index in range(12):
            self.sm.soft_boundary(_signal(f"话题 {index}"), state, f"话题{index}")
        self.assertEqual(len(state.stack), TOPIC_STACK_LIMIT)
        # 落库的栈行数同样受上限约束。
        reloaded = self.sm.load("s1")
        self.assertEqual(len(reloaded.stack), TOPIC_STACK_LIMIT)
        self.assertEqual(
            self.store.max_topic_stack_depth(), TOPIC_STACK_LIMIT
        )
        # 栈顶仍是最新话题。
        self.assertEqual(state.stack[-1].title, "话题11")
        self.assertEqual(reloaded.stack[-1].title, "话题11")

    def test_load_truncates_legacy_long_stack(self) -> None:
        ids = [self.store.create_topic("s1", f"旧话题{i}") for i in range(12)]
        self.store.save_topic_stack("s1", ids)  # 模拟旧版本留下的 12 层栈
        reloaded = self.sm.load("s1")
        self.assertEqual(len(reloaded.stack), TOPIC_STACK_LIMIT)
        self.assertEqual(reloaded.stack[-1].topic_id, ids[-1])
        self.assertEqual(reloaded.stack[0].topic_id, ids[-TOPIC_STACK_LIMIT])

    def test_prune_topic_stacks_shrinks_database(self) -> None:
        ids = [self.store.create_topic("s1", f"旧话题{i}") for i in range(12)]
        self.store.save_topic_stack("s1", ids)
        self.assertEqual(self.store.max_topic_stack_depth(), 12)
        self.assertEqual(self.store.prune_topic_stacks(TOPIC_STACK_LIMIT), 4)
        self.assertEqual(self.store.max_topic_stack_depth(), TOPIC_STACK_LIMIT)
        # 保留的是最近的那几层，顺序不乱。
        reloaded = self.sm.load("s1")
        self.assertEqual([node.topic_id for node in reloaded.stack], ids[-TOPIC_STACK_LIMIT:])
        # 幂等。
        self.assertEqual(self.store.prune_topic_stacks(TOPIC_STACK_LIMIT), 0)


class PoppedStatusTest(_StoreFixture):
    """B2：`popped` 是死状态，必须救回可见状态。"""

    def test_pop_marks_archived_and_returns_nodes(self) -> None:
        a = self.store.create_topic("s1", "旧话题")
        b = self.store.create_topic("s1", "新话题")
        state = TopicState(
            session_id="s1",
            stack=[
                TopicNode(topic_id=a, title="旧话题"),
                TopicNode(topic_id=b, title="新话题"),
            ],
            current_topic="新话题",
            turns_since_switch=2,
        )
        popped = self.sm.pop_to_previous(_signal("说回旧话题"), state)
        self.assertEqual([node.topic_id for node in popped], [b])
        self.assertEqual(self.store.get_topic(b)["status"], "archived")
        self.assertEqual(self.store.get_topic(a)["status"], "active")
        self.assertNotEqual(self.store.get_topic(b)["status"], "popped")

    def test_legacy_popped_rows_are_listed(self) -> None:
        topic = self.store.create_topic("s1", "被弹掉的话题")
        self.store.update_topic(topic, status="popped")
        listed = [row["id"] for row in self.store.list_topics("s1")]
        self.assertIn(topic, listed)

    def test_migration_rewrites_popped_to_archived(self) -> None:
        first = self.store.create_topic("s1", "孤儿一")
        second = self.store.create_topic("s1", "孤儿二")
        self.store.update_topic(first, status="popped")
        self.store.update_topic(second, status="popped")
        self.assertEqual(self.store.migrate_popped_topics(), 2)
        self.assertEqual(self.store.get_topic(first)["status"], "archived")
        self.assertEqual(self.store.get_topic(second)["status"], "archived")
        # 幂等：再跑一次没有可迁移的行。
        self.assertEqual(self.store.migrate_popped_topics(), 0)


class CommandRecognitionTest(unittest.TestCase):
    """P3-2：AstrBot 剥掉唤醒前缀后仍要认得出指令。"""

    def setUp(self) -> None:
        self.perception = Perception(load_config({}).topic)

    def _is_command(self, text: str) -> bool:
        event = SimpleNamespace(
            message_str=text,
            unified_msg_origin="s1",
            get_sender_id=lambda: "u1",
            message_obj=SimpleNamespace(message_id="m1"),
        )
        return self.perception.extract(event).is_command

    def test_bare_command_names_are_detected(self) -> None:
        self.assertTrue(self._is_command("ctm doctor"))
        self.assertTrue(self._is_command("ctm status"))
        self.assertTrue(self._is_command("topicweave list"))
        self.assertTrue(self._is_command("话题织机 状态"))
        self.assertTrue(self._is_command("/ctm doctor"))

    def test_normal_text_is_not_command(self) -> None:
        self.assertFalse(self._is_command("今天ctm怎么样"))
        self.assertFalse(self._is_command("ctm是什么呢"))
        self.assertFalse(self._is_command("我今天不想吃饭"))


class NegationOverwriteTest(unittest.TestCase):
    """P3-1：否定极性翻转必须覆盖旧事实。"""

    def test_polarity_flip_overwrites(self) -> None:
        self.assertTrue(_should_overwrite("用户喜欢喝咖啡，每天两杯", "用户不喜欢喝咖啡"))
        self.assertTrue(_should_overwrite("服务已开启 TLS", "服务已关闭 TLS"))
        self.assertTrue(_should_overwrite("用户知道端口是 8080", "用户不知道端口是 8080"))

    def test_shorter_without_new_value_still_rejected(self) -> None:
        self.assertFalse(_should_overwrite("用户喜欢喝咖啡，每天两杯", "用户喜欢喝咖啡"))

    def test_longer_new_content_still_overwrites(self) -> None:
        self.assertTrue(
            _should_overwrite("用户喜欢喝咖啡", "用户喜欢喝咖啡，每天两杯，不加糖")
        )


class SelfcheckStackDepthTest(_StoreFixture):
    """自检：栈深超上限时给 [!!]，正常时给 [OK]。"""

    def _plugin(self) -> SimpleNamespace:
        return SimpleNamespace(store=self.store)

    def test_warns_when_stack_over_limit(self) -> None:
        ids = [self.store.create_topic("s1", f"话题{i}") for i in range(TOPIC_STACK_LIMIT + 2)]
        self.store.save_topic_stack("s1", ids)
        result = selfcheck._check_store(self._plugin())
        self.assertEqual(result["level"], selfcheck.LEVEL_WARN)
        self.assertIn("最深话题栈", result["detail"])

    def test_ok_within_limit(self) -> None:
        ids = [self.store.create_topic("s1", f"话题{i}") for i in range(3)]
        self.store.save_topic_stack("s1", ids)
        result = selfcheck._check_store(self._plugin())
        self.assertEqual(result["level"], selfcheck.LEVEL_OK)
        self.assertIn("最深话题栈 3 层", result["detail"])


if __name__ == "__main__":
    unittest.main()
