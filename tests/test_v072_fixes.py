"""v0.7.2 修正测试（针对 v0.7.1 整体测试报告）。

覆盖：
- P1：历史脏标题（归档早于回填修复）在启动时一次性回填；
- P2：merge 覆盖不对称 —— 更简略的新内容若无新增「值」不覆盖，避免丢细节。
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
from astrbot_plugin_ctm.ctm.longterm.extractor import MemoryCandidate  # noqa: E402
from astrbot_plugin_ctm.ctm.longterm.manager import (  # noqa: E402
    LongTermMemory,
    _should_overwrite,
)
from astrbot_plugin_ctm.ctm.longterm.store import LongTermStore  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402


def _tmp_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(ignore_cleanup_errors=True)


async def _async(value):
    return value


class DirtyTitleBackfillTest(unittest.TestCase):
    """P1：历史脏标题一次性回填。"""

    def test_rewrites_dirty_titles_and_is_idempotent(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            topic_id = store.create_topic("s1", "cat /etc/resolv …")
            store.update_topic(
                topic_id,
                summary="在解决什么：用户排查 DNS 解析失败，查看 /etc/resolv.conf\n已确认的结论与参数：无",
                status="archived",
            )
            clean_id = store.create_topic("s1", "QQ 平台掉线排查")
            store.update_topic(clean_id, summary="在解决什么：QQ 掉线", status="archived")
            self.assertEqual(backfill_dirty_titles(store), 1)
            fixed = store.get_topic(topic_id)["title"]
            self.assertNotIn("…", fixed)
            self.assertIn("DNS", fixed)
            # 幂等：再跑一次不再修改
            self.assertEqual(backfill_dirty_titles(store), 0)
            # 干净标题保持不变
            self.assertEqual(store.get_topic(clean_id)["title"], "QQ 平台掉线排查")
        finally:
            store.close()
            tmp.cleanup()

    def test_empty_summary_not_touched(self) -> None:
        tmp = _tmp_dir()
        store = Store(Path(tmp.name) / "ctm.db")
        store.init()
        try:
            topic_id = store.create_topic("s1", "无摘要的旧话题…")
            self.assertEqual(backfill_dirty_titles(store), 0)
            self.assertEqual(store.get_topic(topic_id)["title"], "无摘要的旧话题…")
        finally:
            store.close()
            tmp.cleanup()


class MergeOverwriteGuardTest(unittest.TestCase):
    """P2：合并覆盖不对称的护栏。"""

    def test_shorter_new_without_new_value_keeps_old(self) -> None:
        self.assertFalse(
            _should_overwrite(
                "助手部署在 /vol1 路径，端口 6185，已开 TLS",
                "助手部署在 /vol1 路径",
            )
        )

    def test_shorter_new_with_new_value_overwrites(self) -> None:
        self.assertTrue(_should_overwrite("助手部署在 /vol1 路径", "部署在 /vol2"))

    def test_equal_length_new_value_overwrites(self) -> None:
        self.assertTrue(_should_overwrite("助手部署在 /vol1 路径", "助手部署在 /vol2 路径"))

    def test_same_content_not_overwritten(self) -> None:
        self.assertFalse(_should_overwrite("同一句话", "同一句话"))

    def test_merge_keeps_richer_old_content(self) -> None:
        tmp = _tmp_dir()
        store = LongTermStore(Path(tmp.name) / "lt.db")
        store.init()
        manager = LongTermMemory(store, LongTermConfig(), lambda _s: _async(None))
        job = {"platform_id": "test", "sender_id": "10001", "group_id": "", "session_id": "s1"}
        try:
            for content in (
                "助手部署在 /vol1 路径，端口 6185，已开 TLS",
                "助手部署在 /vol1 路径",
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
            self.assertEqual(len(rows), 1)
            self.assertIn("6185", rows[0]["content"], "更丰富的旧内容不应被简略新句冲掉")
        finally:
            store.close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
