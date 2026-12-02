"""v0.8.0-preview.2 修复测试。

覆盖：
- 多级话题栈回溯：命中整栈最相似的旧话题，一次弹到目标（不再只退一层）；
- 回溯三道防抖护栏：最少轮数 / 相似度余量 / 冷却窗口收紧；
- 回溯跳过条件：指令消息、粘性命中、新意图标记；
- 适配器调用：签名匹配判定与内部 `TypeError` 上报（不再被误判成签名不符）。
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.adapters.base import AdapterUnavailable  # noqa: E402
from astrbot_plugin_ctm.ctm.adapters._discovery import call_first  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import (  # noqa: E402
    BACKTRACK_MARGIN,
    BACKTRACK_MARGIN_IN_COOLDOWN,
    TopicNode,
    TopicState,
    TopicStateMachine,
)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


def _signal(text: str, **overrides) -> SimpleNamespace:
    base = {
        "text": text,
        "is_command": False,
        "length": len(text),
        "sticky_hit": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class _StackFixture(unittest.TestCase):
    """三个话题节点的公共夹具：A（最早）→ B → C（当前）。"""

    titles = ("DNS 解析失败排查", "周末去哪儿玩", "周末行程订票")

    def setUp(self) -> None:
        self._tmp = _tmp_dir()
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.cfg = load_config({})
        self.sm = TopicStateMachine(self.store, self.cfg.topic)
        self.ids = {
            title: self.store.create_topic("s1", title) for title in self.titles
        }
        self.state = TopicState(
            session_id="s1",
            stack=[
                TopicNode(topic_id=self.ids[title], title=title)
                for title in self.titles
            ],
            current_topic=self.titles[-1],
            turns_since_switch=3,
        )

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _patch_similarity(self, mapping: dict[str, float]) -> None:
        """按"话题文本 → 相似度"打桩，绕开词面重叠的偶然性。"""

        def fake(topic_text: str, message: str) -> float:
            for key, value in mapping.items():
                if key in topic_text:
                    return value
            return 0.0

        patcher = patch.object(self.sm, "_similarity", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)


class MultiLevelBacktrackTest(_StackFixture):
    """多级栈：回到更早话题应一次到位。"""

    def test_backtrack_target_finds_deepest_match(self) -> None:
        self._patch_similarity(
            {"DNS 解析失败排查": 0.9, "周末去哪儿玩": 0.1, "周末行程订票": 0.05}
        )
        target = self.sm.backtrack_target(_signal("DNS 又解析失败了"), self.state)
        self.assertEqual(target, 0)

    def test_pop_to_target_removes_all_above(self) -> None:
        self._patch_similarity(
            {"DNS 解析失败排查": 0.9, "周末去哪儿玩": 0.1, "周末行程订票": 0.05}
        )
        target = self.sm.backtrack_target(_signal("DNS 又解析失败了"), self.state)
        self.assertIsNotNone(target)
        self.sm.pop_to_previous(_signal("DNS 又解析失败了"), self.state, target_index=target)
        self.assertEqual(len(self.state.stack), 1)
        self.assertEqual(self.state.current_topic, "DNS 解析失败排查")
        # 被弹掉的两个话题在库里标成 archived（preview.2 曾写 popped，preview.3 修正）。
        for title in ("周末去哪儿玩", "周末行程订票"):
            row = self.store.get_topic(self.ids[title])
            self.assertEqual(row["status"], "archived")
        # 恢复的话题回到 active。
        self.assertEqual(self.store.get_topic(self.ids["DNS 解析失败排查"])["status"], "active")

    def test_default_target_keeps_legacy_single_pop(self) -> None:
        self.sm.pop_to_previous(_signal("随便说说"), self.state)
        self.assertEqual(len(self.state.stack), 2)
        self.assertEqual(self.state.current_topic, "周末去哪儿玩")


class BacktrackGuardTest(_StackFixture):
    """三道防抖护栏。"""

    def test_no_backtrack_on_same_turn(self) -> None:
        self._patch_similarity({"DNS 解析失败排查": 0.9})
        self.state.turns_since_switch = 0
        self.assertIsNone(self.sm.backtrack_target(_signal("DNS 又挂了"), self.state))

    def test_no_backtrack_when_current_topic_still_matches(self) -> None:
        self._patch_similarity({"周末行程订票": 0.8})
        self.assertIsNone(self.sm.backtrack_target(_signal("订票"), self.state))

    def test_margin_blocks_ambiguous_match(self) -> None:
        # 旧话题 0.60，当前话题 0.50：领先不足 BACKTRACK_MARGIN。
        self._patch_similarity({"DNS 解析失败排查": 0.60, "周末行程订票": 0.50})
        self.assertIsNone(self.sm.backtrack_target(_signal("DNS 和周末"), self.state))

    def test_margin_allows_clear_match(self) -> None:
        self._patch_similarity({"DNS 解析失败排查": 0.60, "周末行程订票": 0.40})
        self.assertIsNotNone(self.sm.backtrack_target(_signal("DNS 问题"), self.state))

    def test_cooldown_requires_stronger_evidence(self) -> None:
        # 0.70 - 0.50 = 0.20：常态余量(0.15)够，冷却窗口(0.30)不够。
        self._patch_similarity({"DNS 解析失败排查": 0.70, "周末行程订票": 0.50})
        signal = _signal("DNS 问题")
        self.assertIsNotNone(self.sm.backtrack_target(signal, self.state))
        self.state.last_switch_at = time.time()
        self.assertIsNone(self.sm.backtrack_target(signal, self.state))
        self.assertGreater(BACKTRACK_MARGIN_IN_COOLDOWN, BACKTRACK_MARGIN)

    def test_skips_command_sticky_and_new_intent(self) -> None:
        self._patch_similarity({"DNS 解析失败排查": 0.9})
        self.assertIsNone(
            self.sm.backtrack_target(_signal("/ctm status", is_command=True), self.state)
        )
        self.assertIsNone(
            self.sm.backtrack_target(_signal("DNS 又挂了", sticky_hit=True), self.state)
        )
        self.assertIsNone(
            self.sm.backtrack_target(_signal("换个话题：DNS 又挂了"), self.state)
        )


class _AdapterStub:
    """签名兼容 / 内部异常 / 候选名回退三种情况。"""

    async def ok(self, text: str) -> str:
        return f"ok:{text}"

    async def needs_two(self, text: str, extra: str) -> str:
        return "never"

    async def raises_inside(self, text: str) -> str:
        raise TypeError("内部炸了")

    def sync_ok(self, text: str) -> str:
        return f"sync:{text}"


class AdapterCallFirstTest(unittest.IsolatedAsyncioTestCase):
    """`call_first` 不再把内部 TypeError 当成签名不符。"""

    async def test_binds_matching_candidate(self) -> None:
        stub = _AdapterStub()
        self.assertEqual(await call_first(stub, ["needs_two", "ok"], "hi"), "ok:hi")
        self.assertEqual(await call_first(stub, ["sync_ok"], "hi"), "sync:hi")

    async def test_internal_type_error_is_reported(self) -> None:
        stub = _AdapterStub()
        with self.assertRaises(AdapterUnavailable):
            await call_first(stub, ["raises_inside"], "hi")

    async def test_all_candidates_unavailable(self) -> None:
        stub = _AdapterStub()
        with self.assertRaises(AdapterUnavailable):
            await call_first(stub, ["needs_two"], "hi")


if __name__ == "__main__":
    unittest.main()
