"""R8-B ActivePluginSlot 单元测试（纯标准库）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.ctm.runtime import ActivePluginSlot  # noqa: E402


class ActivePluginSlotTest(unittest.TestCase):
    def test_activate_and_last_writer_wins(self) -> None:
        slot = ActivePluginSlot()
        a, b = object(), object()
        self.assertIsNone(slot.get())
        slot.activate(a)
        self.assertIs(slot.get(), a)
        slot.activate(b)
        self.assertIs(slot.get(), b)

    def test_deactivate_only_current(self) -> None:
        slot = ActivePluginSlot()
        a, b = object(), object()
        slot.activate(a)
        slot.activate(b)
        slot.deactivate(a)
        self.assertIs(slot.get(), b)
        slot.deactivate(b)
        self.assertIsNone(slot.get())


if __name__ == "__main__":
    unittest.main()
