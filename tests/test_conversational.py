"""输入净化回归：注入块/代码/URL/命令/内部枚举/短句不生成脏话题。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm import perception as pc  # noqa: E402
from astrbot_plugin_ctm.ctm.archiver import sanitize_topic_titles  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402
from astrbot_plugin_ctm.ctm.topic_state import TopicStateMachine  # noqa: E402
from astrbot_plugin_ctm.config import TopicConfig  # noqa: E402


class ReasonTest(unittest.TestCase):
    def test_system_injection(self) -> None:
        self.assertEqual(
            pc.non_conversational_reason("<system_reminder>请记住上下文</system_reminder>"),
            "system_injection",
        )
        self.assertEqual(pc.non_conversational_reason("  <system_reminder> ..."), "system_injection")

    def test_code_block(self) -> None:
        self.assertEqual(
            pc.non_conversational_reason("```python\nprint(1)\n```"), "code_block"
        )

    def test_url_only(self) -> None:
        self.assertEqual(
            pc.non_conversational_reason("https://github.com/xun-hen/astrbot_plugin_ctm"),
            "url_only",
        )
        self.assertEqual(
            pc.non_conversational_reason("这个链接 https://example.com 怎么打不开"),
            "",
        )

    def test_shell_command(self) -> None:
        self.assertEqual(
            pc.non_conversational_reason("cat /etc/resolv.conf"), "shell_command"
        )
        # 中文提问不以命令为意图，不能被误杀。
        self.assertEqual(pc.non_conversational_reason("git 怎么用"), "")

    def test_internal_enum(self) -> None:
        self.assertEqual(pc.non_conversational_reason("judge_sim_continue"), "internal_enum")
        self.assertEqual(pc.non_conversational_reason("continue"), "internal_enum")
        self.assertEqual(pc.non_conversational_reason("继续"), "")

    def test_too_short_and_normal(self) -> None:
        self.assertEqual(pc.non_conversational_reason("好"), "too_short")
        self.assertEqual(pc.non_conversational_reason("今天好累啊"), "")
        self.assertTrue(pc.is_conversational("周末去哪儿玩"))
        self.assertFalse(pc.is_conversational("```\nx\n```"))

    def test_media_placeholder_is_conversational(self) -> None:
        self.assertEqual(pc.non_conversational_reason("[图片×3]"), "")

    def test_perception_sets_reason(self) -> None:
        class Event:
            unified_msg_origin = "webchat:Friend:u1"
            message_str = "<system_reminder>hi</system_reminder>"
            message_obj = None

        signal = pc.Perception(TopicConfig()).extract(Event())
        self.assertEqual(signal.non_conversational, "system_injection")


class TitleTest(unittest.TestCase):
    def test_dirty_title_fallback(self) -> None:
        sm = TopicStateMachine(Store(Path(tempfile.mkdtemp()) / "x.db"), TopicConfig())
        self.assertEqual(sm.title_for("<system_reminder>hi"), "未命名对话")
        self.assertEqual(sm.title_for("judge_sim_continue"), "未命名对话")
        self.assertEqual(sm.title_for("https://example.com/a"), "未命名对话")
        self.assertEqual(sm.title_for("cat /etc/resolv.conf"), "未命名对话")
        self.assertEqual(sm.title_for("周末去哪儿玩"), "周末去哪儿玩")
        self.assertEqual(sm.title_for("[图片×3]"), "图片消息")

    def test_sanitize_existing_titles_idempotent(self) -> None:
        store = Store(Path(tempfile.mkdtemp()) / "x.db")
        store.init()
        dirty = store.create_topic("s", "<system_reminder…")
        coded = store.create_topic("s", "cat /etc/resolv …")
        clean = store.create_topic("s", "周末看展")
        self.assertEqual(sanitize_topic_titles(store), 2)
        rows = {row["id"]: row for row in store.list_all_topics()}
        self.assertEqual(rows[dirty]["title"], "未命名对话")
        self.assertEqual(rows[coded]["title"], "未命名对话")
        self.assertEqual(rows[clean]["title"], "周末看展")
        self.assertEqual(sanitize_topic_titles(store), 0)
