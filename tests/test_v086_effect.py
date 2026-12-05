"""v0.8.6-preview.4：自检的「功能闭环」项（避免全绿但功能没实现）。

固定项只能证明接线正确；这里用运行期计数证明能力真的产出过：
媒体识别、聚合合并、短期/长期召回、摘要生成。
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm import selfcheck  # noqa: E402
from astrbot_plugin_ctm.ctm.aggregation import Aggregator  # noqa: E402
from astrbot_plugin_ctm.ctm.observability import Diag  # noqa: E402


def _plugin(diag: Diag | None = None, cfg=None) -> SimpleNamespace:
    return SimpleNamespace(diag=diag or Diag(), cfg=cfg or load_config({}))


def _by_id(result: dict) -> dict[str, dict]:
    return {item["id"]: item for item in result["items"]}


class DiagMarkTest(unittest.TestCase):
    def test_mark_counts_and_reset(self) -> None:
        diag = Diag()
        diag.mark("media")
        diag.mark("media")
        self.assertEqual(diag.features["media"], 2)
        self.assertGreater(diag.feature_last["media"], 0)
        diag.reset()
        self.assertEqual(diag.features, {})
        self.assertEqual(diag.entries, 0)

    def test_mark_ignores_empty_name(self) -> None:
        diag = Diag()
        diag.mark("")
        self.assertEqual(diag.features, {})


class EffectCheckHiddenTest(unittest.TestCase):
    """样本不足时不出现（固定项不增不减的契约）。"""

    def test_not_shown_with_few_entries(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = selfcheck.EFFECT_MIN_ENTRIES - 1
        self.assertNotIn("effect", _by_id(selfcheck.run(plugin)))

    def test_shown_after_enough_entries(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = selfcheck.EFFECT_MIN_ENTRIES
        self.assertIn("effect", _by_id(selfcheck.run(plugin)))


class EffectCheckResultTest(unittest.TestCase):
    def test_ok_when_all_features_produced(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = 30
        for name in ("media", "aggregation_merge", "recall", "lt_recall", "summary"):
            plugin.diag.mark(name)
        item = _by_id(selfcheck.run(plugin))["effect"]
        self.assertEqual(item["level"], selfcheck.LEVEL_OK)
        self.assertIn("媒体 1", item["detail"])
        self.assertIn("聚合合并 1", item["detail"])

    def test_warn_when_empty_text_skips_without_media(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = 12
        for _ in range(3):
            plugin.diag.mark("empty_text_skip")
        item = _by_id(selfcheck.run(plugin))["effect"]
        self.assertEqual(item["level"], selfcheck.LEVEL_WARN)
        self.assertIn("疑似组件类型", item["detail"])

    def test_no_warn_for_one_or_two_empty_skips(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = 12
        plugin.diag.mark("empty_text_skip")
        plugin.diag.mark("empty_text_skip")
        item = _by_id(selfcheck.run(plugin))["effect"]
        self.assertEqual(item["level"], selfcheck.LEVEL_OK)

    def test_warn_when_aggregation_never_merges(self) -> None:
        plugin = _plugin()
        plugin.diag.entries = selfcheck.EFFECT_AGG_MIN_ENTRIES + 1
        plugin.diag.mark("decision")
        item = _by_id(selfcheck.run(plugin))["effect"]
        self.assertEqual(item["level"], selfcheck.LEVEL_WARN)
        self.assertIn("从未合并过任何一轮", item["detail"])

    def test_no_aggregation_warn_when_disabled(self) -> None:
        cfg = load_config({"topic": {"aggregation_enabled": False}})
        plugin = _plugin(cfg=cfg)
        plugin.diag.entries = selfcheck.EFFECT_AGG_MIN_ENTRIES + 1
        item = _by_id(selfcheck.run(plugin))["effect"]
        self.assertEqual(item["level"], selfcheck.LEVEL_OK)


class AggregationMergeCallbackTest(unittest.IsolatedAsyncioTestCase):
    """聚合真的合并时触发 on_merge（自检计数的来源）。"""

    async def test_merge_callback_reports_batch_size(self) -> None:
        shown: list[int] = []
        aggregator = Aggregator(
            enabled=True,
            debounce_seconds=0.05,
            max_wait_seconds=1.0,
            media_window_seconds=0.05,
            media_max_wait_seconds=1.0,
            on_merge=shown.append,
        )
        key = ("s1", "u1")
        owner = SimpleNamespace(
            message_str="第一句",
            message_obj=SimpleNamespace(message=[SimpleNamespace(type="Plain")]),
            stop_event=lambda: None,
        )
        follower = SimpleNamespace(
            message_str="第二句",
            message_obj=SimpleNamespace(message=[SimpleNamespace(type="Plain")]),
            stop_event=lambda: None,
        )
        task = asyncio.create_task(aggregator.accept(owner, key=key, text="第一句"))
        await asyncio.sleep(0.01)
        self.assertFalse(await aggregator.accept(follower, key=key, text="第二句"))
        self.assertTrue(await task)
        self.assertEqual(shown, [2])


if __name__ == "__main__":
    unittest.main()
