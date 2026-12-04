"""v0.8.5（原 0.8.0-preview 线）多图不聚合修复测试。

对应报告 `ctm-多图不聚合问题报告-2026-12-02.md`：
- 纯图消息（`message_str == ""`）过去被 `empty_text` 闸门挡在聚合器之前；
- 聚合器的 `extra_components` 通路本身是好的，缺的是入口判定与占位文本；
- 聚合窗口上限从 12s/6s 放宽到 30s/15s（真机实测图片间隔 16–25s）。

全部用假事件对象，不依赖 AstrBot 运行时，能进 CI。
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402
from astrbot_plugin_ctm.ctm.aggregation import Aggregator, Round  # noqa: E402
from astrbot_plugin_ctm.ctm.perception import (  # noqa: E402
    MEDIA_TYPES,
    Perception,
    component_type,
    component_types,
    is_sticker,
    media_components,
    media_placeholder,
    with_media_placeholder,
)

try:  # 真实 AstrBot 组件：CI 里没有运行时，能 import 才测（2026-12-03 复核要求）
    from astrbot.core.message.components import ComponentType, Image as RealImage
    from astrbot.core.message.components import Plain as RealPlain

    HAS_ASTRBOT_COMPONENTS = True
except Exception:  # noqa: BLE001
    HAS_ASTRBOT_COMPONENTS = False
    ComponentType = RealImage = RealPlain = None  # type: ignore[assignment]


class FakeEvent:
    """最小事件替身：message_str + message_obj.message。"""

    def __init__(self, text: str, *, components: list | None = None) -> None:
        self.message_str = text
        self.message_obj = SimpleNamespace(
            message=components
            if components is not None
            else [SimpleNamespace(type="plain")]
        )
        self.stopped = False

    def stop_event(self) -> None:
        self.stopped = True


def image() -> SimpleNamespace:
    return SimpleNamespace(type="image")


def plain() -> SimpleNamespace:
    return SimpleNamespace(type="plain")


def _perception() -> Perception:
    return Perception(load_config({}).topic)


class MediaDetectionTest(unittest.TestCase):
    """感知层能看见纯图消息。"""

    def test_media_types(self) -> None:
        self.assertTrue({"image", "file", "record", "video"} <= MEDIA_TYPES)

    def test_pure_image_signal_has_zero_text_and_media_count(self) -> None:
        event = FakeEvent("", components=[image()])
        signal = _perception().extract(event)
        self.assertEqual(signal.text, "")
        self.assertEqual(signal.media_count, 1)

    def test_text_message_has_no_media(self) -> None:
        signal = _perception().extract(FakeEvent("今天好累", components=[plain()]))
        self.assertEqual(signal.media_count, 0)
        self.assertEqual(signal.text, "今天好累")

    def test_mixed_message_counts_media(self) -> None:
        event = FakeEvent("看这张图", components=[plain(), image(), image()])
        self.assertEqual(media_components(event).__len__(), 2)
        self.assertEqual(_perception().extract(event).media_count, 2)

    def test_placeholder_text(self) -> None:
        self.assertEqual(media_placeholder(FakeEvent("", components=[image()])), "[图片×1]")
        self.assertEqual(
            media_placeholder(FakeEvent("", components=[image(), image(), image()])),
            "[图片×3]",
        )
        self.assertEqual(media_placeholder(FakeEvent("", components=[plain()])), "")
        self.assertEqual(media_placeholder(FakeEvent("有字", components=[image()])), "[图片×1]")


class MediaPlaceholderTest(unittest.TestCase):
    """空文本 + 有媒体 → 补占位；空文本 + 无媒体 → 保持空（继续 skip）。"""

    def test_pure_image_gets_placeholder(self) -> None:
        event = FakeEvent("", components=[image(), image()])
        signal = _perception().extract(event)
        filled = with_media_placeholder(event, signal)
        self.assertEqual(filled.text, "[图片×2]")
        self.assertEqual(event.message_str, "[图片×2]")
        self.assertEqual(event.message_obj.message_str, "[图片×2]")
        # 图片链没被改动。
        self.assertEqual(len(media_components(event)), 2)

    def test_text_message_untouched(self) -> None:
        event = FakeEvent("原文本", components=[plain()])
        signal = _perception().extract(event)
        self.assertIs(with_media_placeholder(event, signal), signal)
        self.assertEqual(event.message_str, "原文本")

    def test_empty_without_media_stays_empty(self) -> None:
        event = FakeEvent("", components=[plain()])
        signal = _perception().extract(event)
        self.assertIs(with_media_placeholder(event, signal), signal)
        # 无媒体无文本 → 仍然是空串，调用方照旧 skip empty_text。
        self.assertEqual(signal.text, "")


class PureImageAggregationTest(unittest.IsolatedAsyncioTestCase):
    """纯图消息能进聚合器，并合并进同一轮。"""

    async def test_three_pure_images_merge_into_one_round(self) -> None:
        aggregator = Aggregator(
            enabled=True,
            debounce_seconds=0.05,
            max_wait_seconds=1.0,
            media_window_seconds=0.05,
            media_max_wait_seconds=1.0,
        )
        key = ("s1", "u1")
        first = FakeEvent("", components=[image()])
        second = FakeEvent("", components=[image()])
        third = FakeEvent("", components=[image()])
        owner_task = asyncio.create_task(aggregator.accept(first, key=key, text=""))
        await asyncio.sleep(0.01)
        self.assertFalse(await aggregator.accept(second, key=key, text=""))
        await asyncio.sleep(0.01)
        self.assertFalse(await aggregator.accept(third, key=key, text=""))
        self.assertTrue(await owner_task)
        # 三张图都进了 owner 的消息链，且只结算一次。
        self.assertEqual(len(media_components(first)), 3)
        self.assertTrue(second.stopped)
        # 合并后文本仍是空串（占位由调用方补），图片由 reconstruct 追加。
        self.assertEqual(first.message_str, "")

    async def test_text_plus_images_keeps_both(self) -> None:
        aggregator = Aggregator(
            enabled=True,
            debounce_seconds=0.05,
            max_wait_seconds=1.0,
            media_window_seconds=0.05,
            media_max_wait_seconds=1.0,
        )
        key = ("s1", "u1")
        owner = FakeEvent("看这两张", components=[plain(), image()])
        follower = FakeEvent("还有这张", components=[plain(), image()])
        owner_task = asyncio.create_task(aggregator.accept(owner, key=key, text="看这两张"))
        await asyncio.sleep(0.01)
        self.assertFalse(await aggregator.accept(follower, key=key, text="还有这张"))
        self.assertTrue(await owner_task)
        self.assertIn("看这两张", owner.message_str)
        self.assertIn("还有这张", owner.message_str)
        self.assertEqual(len(media_components(owner)), 2)


class ComponentTypeNormalizationTest(unittest.TestCase):
    """真机组件是枚举/首字母大写；早期 str(type) 会让 media_count 恒为 0。"""

    def test_enum_like_type_is_lowercased(self) -> None:
        enum_like = SimpleNamespace(value="Image")
        self.assertEqual(component_type(SimpleNamespace(type=enum_like)), "image")
        self.assertEqual(component_type(SimpleNamespace(type="Image")), "image")
        self.assertEqual(component_type(SimpleNamespace(type="Plain")), "plain")
        self.assertEqual(component_type(SimpleNamespace()), "")

    def test_uppercase_image_counts_as_media(self) -> None:
        event = FakeEvent("", components=[SimpleNamespace(type="Image")])
        self.assertEqual(len(media_components(event)), 1)
        self.assertEqual(media_placeholder(event), "[图片×1]")
        self.assertEqual(component_types(event), ["Image"])

    def test_plain_uppercase_is_not_media(self) -> None:
        event = FakeEvent("", components=[SimpleNamespace(type="Plain")])
        self.assertEqual(media_components(event), [])
        self.assertTrue(with_media_placeholder(event, _perception().extract(event)).text == "")

    def test_sticker_is_excluded(self) -> None:
        sticker = SimpleNamespace(type="Image", summary="[动画表情]")
        normal = SimpleNamespace(type="Image")
        self.assertTrue(is_sticker(sticker))
        self.assertFalse(is_sticker(normal))
        event = FakeEvent("", components=[sticker])
        self.assertEqual(media_components(event), [])


@unittest.skipUnless(HAS_ASTRBOT_COMPONENTS, "AstrBot runtime not installed")
class RealComponentWiringTest(unittest.IsolatedAsyncioTestCase):
    """用真实 AstrBot 组件验证接线（不再只用 SimpleNamespace 假对象）。"""

    def test_real_image_detected(self) -> None:
        event = FakeEvent("", components=[RealImage(file="http://example.com/a.png")])
        self.assertEqual(component_type(event.message_obj.message[0]), "image")
        self.assertEqual(len(media_components(event)), 1)
        self.assertEqual(_perception().extract(event).media_count, 1)

    def test_real_plain_not_media(self) -> None:
        event = FakeEvent("你好", components=[RealPlain(text="你好")])
        self.assertEqual(media_components(event), [])
        self.assertEqual(component_type(event.message_obj.message[0]), "plain")

    async def test_real_plain_follower_not_duplicated_into_extra(self) -> None:
        aggregator = Aggregator(
            enabled=True,
            debounce_seconds=0.05,
            max_wait_seconds=1.0,
            media_window_seconds=0.05,
            media_max_wait_seconds=1.0,
        )
        key = ("s1", "u1")
        owner = FakeEvent("第一句", components=[RealPlain(text="第一句")])
        follower = FakeEvent("第二句", components=[RealPlain(text="第二句")])
        owner_task = asyncio.create_task(aggregator.accept(owner, key=key, text="第一句"))
        await asyncio.sleep(0.01)
        self.assertFalse(await aggregator.accept(follower, key=key, text="第二句"))
        self.assertTrue(await owner_task)
        # 文本合并进 message_str 即可；plain 组件不应被当成 extra 重复追加。
        self.assertEqual(len(owner.message_obj.message), 1)
        self.assertIn("第一句", owner.message_str)
        self.assertIn("第二句", owner.message_str)


class MediaPlaceholderJudgementTest(unittest.TestCase):
    """P1-3：占位文本不参与相似度/标题。"""

    def test_is_media_placeholder(self) -> None:
        from astrbot_plugin_ctm.ctm.perception import is_media_placeholder

        self.assertTrue(is_media_placeholder("[图片×3]"))
        self.assertTrue(is_media_placeholder("  [图片×1]  "))
        self.assertFalse(is_media_placeholder("[图片]"))
        self.assertFalse(is_media_placeholder("看这张图"))

    def test_placeholder_title(self) -> None:
        import tempfile

        from astrbot_plugin_ctm.ctm.store import Store
        from astrbot_plugin_ctm.ctm.topic_state import TopicStateMachine

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        store = Store(Path(tmp.name) / "t.db")
        store.init()
        try:
            sm = TopicStateMachine(store, load_config({}).topic)
            self.assertEqual(sm.title_for("[图片×3]"), "图片消息")
            self.assertEqual(sm.title_for("周末去哪儿玩"), "周末去哪儿玩")
        finally:
            store.close()
            tmp.cleanup()

    def test_heuristic_treats_placeholder_as_continue(self) -> None:
        from astrbot_plugin_ctm.ctm.topic_judge import VERDICT_CONTINUE, heuristic

        state = SimpleNamespace(
            focus=lambda: SimpleNamespace(last_active_at=0.0),
            current_topic="周末去哪儿玩",
            stack=[SimpleNamespace(title="周末去哪儿玩", summary="")],
        )
        result = heuristic("[图片×3]", state)
        self.assertEqual(result.verdict, VERDICT_CONTINUE)
        self.assertEqual(result.similarity, 0.0)
        self.assertIn("纯媒体占位", result.reason)

    def test_backfill_placeholder_title(self) -> None:
        from astrbot_plugin_ctm.ctm.archiver import (
            _backfill_title,
            _needs_title_backfill,
        )

        self.assertTrue(_needs_title_backfill("图片 3"))
        self.assertTrue(_needs_title_backfill("图片×3"))
        self.assertTrue(_needs_title_backfill("new"))
        self.assertEqual(_backfill_title("图片 3", ""), "图片消息")


class AggregationWindowDefaultTest(unittest.TestCase):
    """窗口默认值放宽（真机图片间隔 16–25s）。"""

    def test_config_defaults(self) -> None:
        cfg = load_config({})
        self.assertEqual(cfg.topic.aggregation_max_wait_seconds, 30.0)
        self.assertEqual(cfg.topic.aggregation_adaptive_max_seconds, 15.0)

    def test_legacy_saved_values_are_upgraded(self) -> None:
        """老配置里的 12/6 是旧默认值，保存值会盖住新默认，必须升级（2026-12-03 复核卡点 1）。"""
        cfg = load_config(
            {
                "topic": {
                    "aggregation_max_wait_seconds": 12.0,
                    "aggregation_adaptive_max_seconds": 6.0,
                }
            }
        )
        self.assertEqual(cfg.topic.aggregation_max_wait_seconds, 30.0)
        self.assertEqual(cfg.topic.aggregation_adaptive_max_seconds, 15.0)

    def test_custom_values_are_not_touched(self) -> None:
        cfg = load_config(
            {
                "topic": {
                    "aggregation_max_wait_seconds": 12.0,
                    "aggregation_adaptive_max_seconds": 10.0,
                }
            }
        )
        self.assertEqual(cfg.topic.aggregation_max_wait_seconds, 12.0)
        self.assertEqual(cfg.topic.aggregation_adaptive_max_seconds, 10.0)

    def test_schema_matches_defaults(self) -> None:
        schema = json.loads(
            (ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        topic = schema["topic"]["items"]
        self.assertEqual(
            topic["aggregation_max_wait_seconds"]["default"], 30.0
        )
        self.assertEqual(
            topic["aggregation_adaptive_max_seconds"]["default"], 15.0
        )


if __name__ == "__main__":
    unittest.main()


class _Clock:
    """可推进的假时钟（聚合器支持注入）。"""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class MediaWindowTest(unittest.IsolatedAsyncioTestCase):
    """媒体轮独立长窗口 + 尾部防抖（2026-12-03 聚合窗口策略报告）。"""

    def _agg(self, clock: _Clock) -> Aggregator:
        return Aggregator(
            enabled=True,
            debounce_seconds=5.0,
            max_wait_seconds=30.0,
            media_window_seconds=20.0,
            media_max_wait_seconds=60.0,
            clock=clock,
        )

    async def _open_round(self, agg: Aggregator, event: FakeEvent, text: str = ""):
        task = asyncio.create_task(agg.accept(event, key=("s1", "u1"), text=text))
        await asyncio.sleep(0)
        rounds = agg.active_rounds()
        return task, rounds[0] if rounds else {}

    async def _cleanup(self, agg: Aggregator, task) -> None:
        agg._rounds.pop(("s1", "u1"), None)  # noqa: SLF001 - 测试清理
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    async def test_media_round_uses_media_window(self) -> None:
        clock = _Clock()
        agg = self._agg(clock)
        event = FakeEvent("", components=[image()])
        task, info = await self._open_round(agg, event)
        self.assertEqual(info["window_kind"], "media")
        self.assertEqual(info["window_seconds"], 20.0)
        self.assertEqual(info["max_wait_seconds"], 60.0)
        await self._cleanup(agg, task)

    async def test_text_round_uses_base_window(self) -> None:
        clock = _Clock()
        agg = self._agg(clock)
        event = FakeEvent("你好", components=[plain()])
        task, info = await self._open_round(agg, event, text="你好")
        self.assertEqual(info["window_kind"], "text")
        self.assertEqual(info["window_seconds"], 5.0)
        self.assertEqual(info["max_wait_seconds"], 30.0)
        await self._cleanup(agg, task)

    async def test_media_follower_upgrades_text_round(self) -> None:
        clock = _Clock()
        agg = self._agg(clock)
        owner = FakeEvent("先说一句", components=[plain()])
        task, info = await self._open_round(agg, owner, text="先说一句")
        self.assertEqual(info["window_kind"], "text")
        follower = FakeEvent("", components=[image()])
        self.assertFalse(await agg.accept(follower, key=("s1", "u1"), text=""))
        upgraded = agg.active_rounds()[0]
        self.assertEqual(upgraded["window_kind"], "media")
        self.assertEqual(upgraded["window_seconds"], 20.0)
        self.assertEqual(upgraded["max_wait_seconds"], 60.0)
        await self._cleanup(agg, task)

    async def test_tail_debounce_and_total_cap(self) -> None:
        clock = _Clock()
        agg = self._agg(clock)
        rnd = Round(
            key=("s1", "u1"),
            owner_event=None,
            created_at=0.0,
            last_at=15.0,
            wait_seconds=20.0,
            max_wait_seconds=60.0,
            has_media=True,
        )
        # 安静期从最后一条算：now=20 → 20 - (20-15) = 15
        self.assertEqual(agg._next_wait(rnd, now=20.0), 15.0)  # noqa: SLF001
        # 总上限优先：now=59 → remaining=1 < quiet
        rnd.last_at = 59.0
        self.assertEqual(agg._next_wait(rnd, now=59.0), 1.0)  # noqa: SLF001
        # 超过总上限 → 立即结算
        self.assertEqual(agg._next_wait(rnd, now=70.0), 0.0)  # noqa: SLF001


class MediaWindowConfigTest(unittest.TestCase):
    """配置项与默认值。"""

    def test_defaults(self) -> None:
        cfg = load_config({}).topic
        self.assertEqual(cfg.aggregation_debounce_seconds, 5.0)
        self.assertEqual(cfg.aggregation_media_window_seconds, 20.0)
        self.assertEqual(cfg.aggregation_media_max_wait_seconds, 60.0)

    def test_schema_has_media_window(self) -> None:
        schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
        topic = schema["topic"]["items"]
        self.assertEqual(topic["aggregation_media_window_seconds"]["default"], 20.0)
        self.assertEqual(topic["aggregation_media_max_wait_seconds"]["default"], 60.0)


if __name__ == "__main__":
    unittest.main()
