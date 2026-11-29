"""v0.7.1 修正测试（针对 v0.7.0 复核报告）。

覆盖：
- 问题 5：合并命中时内容不同要用新内容覆盖旧值；
- 问题 8：`/ctm purge` 命令层管理员校验；
- 可选：标题在标点处收尾，不再 24 字硬截切断词；
- 遗留：兜底路径（`verdict=None`）改用 Overlap，短句不再被长标题稀释成 0。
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
from astrbot_plugin_ctm.ctm.archiver import _clip_title  # noqa: E402
from astrbot_plugin_ctm.ctm.commands import CtmCommands  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.config import LongTermConfig  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.extractor import MemoryCandidate  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import LongTermMemory  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import (  # noqa: E402
    TopicNode,
    TopicState,
    TopicStateMachine,
)


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


async def _async(value):
    return value


class MergeOverwritesContentTest(unittest.TestCase):
    """问题 5：合并命中且内容不同时用新内容覆盖。"""

    def _apply(self, manager, job, content: str) -> None:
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

    def test_differing_value_overwrites_stale_content(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        job = {"platform_id": "test", "sender_id": "10001", "group_id": "", "session_id": "s1"}
        try:
            self._apply(manager, job, "助手部署在 /vol1 路径")
            self._apply(manager, job, "助手部署在 /vol2 路径")
            rows = store.list_scope("user", "test:10001", statuses=("active", "candidate"))
            self.assertEqual(len(rows), 1, "高度重合应合并成一条")
            self.assertIn("vol2", rows[0]["content"], "旧值应被新证据覆盖，而不是保留 /vol1")
        finally:
            store.close()
            tmp.cleanup()


class PurgeAdminTest(unittest.IsolatedAsyncioTestCase):
    """问题 8：purge 命令层管理员校验。"""

    def _event(self, *, admin: bool) -> SimpleNamespace:
        return SimpleNamespace(
            unified_msg_origin="s1",
            is_admin=lambda: admin,
            get_sender_id=lambda: "u1",
        )

    async def test_non_admin_rejected_and_nothing_deleted(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            store.ensure_session("probe:a", "u")
            commands = CtmCommands(SimpleNamespace(store=store))
            text = await commands.purge(self._event(admin=False), ["probe:"])
            self.assertIn("仅管理员", text)
            self.assertEqual(store.stats()["sessions"], 1, "非管理员不应删除任何数据")
        finally:
            store.close()
            tmp.cleanup()

    async def test_admin_can_purge(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            store.ensure_session("probe:a", "u")
            commands = CtmCommands(SimpleNamespace(store=store))
            text = await commands.purge(self._event(admin=True), ["probe:"])
            self.assertNotIn("仅管理员", text)
            self.assertEqual(store.stats()["sessions"], 0)
        finally:
            store.close()
            tmp.cleanup()


class ClipTitleTest(unittest.TestCase):
    """可选：标题在标点处收尾。"""

    def test_short_title_unchanged(self) -> None:
        self.assertEqual(_clip_title("QQ 平台掉线"), "QQ 平台掉线")

    def test_long_title_clips_at_punctuation(self) -> None:
        source = "围绕高三生的作息与健康做陪伴式督促：连续三小时英语后提醒补水"
        title = _clip_title(source)
        self.assertLessEqual(len(title), 24)
        self.assertEqual(title, "围绕高三生的作息与健康做陪伴式督促")
        self.assertFalse(title.endswith("英"), "不应把词切断在「英」")

    def test_long_title_without_punctuation_hard_clips(self) -> None:
        title = _clip_title("一二三四五六七八九十一二三四五六七八九十一二三四五六七八")
        self.assertLessEqual(len(title), 24)


class FallbackSimilarityTest(unittest.TestCase):
    """遗留：verdict=None 时兜底用 Overlap，短句不再被长标题稀释成 0。"""

    def test_short_overlapping_message_is_not_soft_boundary(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            cfg = load_config({})
            sm = TopicStateMachine(store, cfg.topic)  # 不传 scorer → 走兜底
            now = time.time()
            state = TopicState(
                session_id="s1",
                stack=[
                    TopicNode(
                        topic_id=1,
                        title="QQ挂了",
                        summary="AstrBot 的 QQ 平台掉线，报错 DNS 解析失败，光猫断线",
                        created_at=now,
                        last_active_at=now,
                    )
                ],
                current_topic="QQ挂了",
                turns_since_switch=10,
                last_switch_at=0.0,
            )
            signal = SimpleNamespace(
                text="DNS 解析失败", is_command=False, length=6, sticky_hit=False
            )
            self.assertFalse(sm.should_soft_boundary(signal, state, verdict=None))
        finally:
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
