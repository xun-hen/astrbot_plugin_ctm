"""M6 平台能力探测单测：四类消息、平台名、媒体窗口与矩阵。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm import capabilities  # noqa: E402


class Component:
    def __init__(self, type_value: str, **extra) -> None:
        self.type = type_value
        for key, value in extra.items():
            setattr(self, key, value)


class Event:
    def __init__(self, origin: str, components: list[object]) -> None:
        self.unified_msg_origin = origin
        self.message_obj = type("Message", (), {"message": components})()


class CapabilitiesTest(unittest.TestCase):
    def test_text_only_does_not_use_media_window(self) -> None:
        caps = capabilities.detect(Event("webchat:Friend:u1", [Component("Plain")]))
        self.assertEqual(caps.platform, "webchat")
        self.assertTrue(caps.has_text)
        self.assertEqual(caps.media_count, 0)
        self.assertFalse(caps.uses_media_window)

    def test_image_file_quote_detected(self) -> None:
        caps = capabilities.detect(
            Event(
                "default:Friend:u1",
                [
                    Component("Plain"),
                    Component("Image"),
                    Component("File"),
                    Component("Reply"),
                ],
            )
        )
        self.assertEqual(caps.platform, "default")
        self.assertEqual(caps.image_count, 1)
        self.assertEqual(caps.file_count, 1)
        self.assertTrue(caps.quote)
        self.assertEqual(caps.media_count, 2)
        self.assertTrue(caps.uses_media_window)
        self.assertIn("image", caps.component_types)

    def test_sticker_not_counted_as_media(self) -> None:
        caps = capabilities.detect(
            Event("default:Friend:u1", [Component("Image", summary="表情包")])
        )
        self.assertEqual(caps.image_count, 0)
        self.assertEqual(caps.media_count, 0)

    def test_missing_fields_are_safe(self) -> None:
        caps = capabilities.detect(object())
        self.assertEqual(caps.platform, "unknown")
        self.assertEqual(caps.media_count, 0)
        self.assertFalse(caps.has_text)

    def test_matrix_covers_three_platforms(self) -> None:
        rows = capabilities.matrix()
        names = {row["platform"] for row in rows}
        self.assertEqual(names, {"aiocqhttp", "qq_official", "telegram"})
        rows[0]["platform"] = "mutated"
        self.assertEqual(capabilities.matrix()[0]["platform"], "aiocqhttp")

    def test_to_dict_is_json_ready(self) -> None:
        caps = capabilities.detect(Event("telegram:Friend:u1", [Component("Plain")]))
        data = caps.to_dict()
        self.assertEqual(data["platform"], "telegram")
        self.assertIsInstance(data["component_types"], list)
