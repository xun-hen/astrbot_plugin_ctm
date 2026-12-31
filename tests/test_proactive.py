"""M2 主动行为单测：闸门矩阵、去重、投递降级、无平台调用（假时钟、纯标准库）。"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import ProactiveConfig, load_config  # noqa: E402
from astrbot_plugin_ctm.ctm import proactive as pa  # noqa: E402
from astrbot_plugin_ctm.ctm.store import Store  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")


def ts(*args: int) -> float:
    """按 Asia/Shanghai 本地时间造时间戳。"""
    return datetime(*args, tzinfo=TZ).timestamp()


class FakeStore:
    """只实现主动行为用到的读取/写入，行为与真实 Store 对齐。"""

    def __init__(self) -> None:
        self.sessions: dict[str, float] = {}
        self.relationships: list[dict] = []
        self.meta: dict[str, object] = {}
        self.intents: dict[str, dict] = {}

    def session_last_active(self, session_id: str) -> float:
        return float(self.sessions.get(session_id, 0.0))

    def list_relationships(self, limit: int = 200) -> list[dict]:
        return list(self.relationships)[:limit]

    def latest_topic_title(self, session_id: str) -> str:
        return "周末计划"

    def get_meta(self, key: str, default=None):
        return self.meta.get(key, default)

    def set_meta(self, key: str, value) -> None:
        self.meta[key] = value

    def count_proactive_since(self, session_id, since, statuses=("sent", "acked")):
        return sum(
            1
            for row in self.intents.values()
            if row["session_id"] == session_id
            and row["created_at"] >= since
            and row["status"] in statuses
        )

    def has_proactive_intent(self, session_id, kind, since) -> bool:
        return any(
            row["session_id"] == session_id
            and row["kind"] == kind
            and row["created_at"] >= since
            for row in self.intents.values()
        )

    def insert_proactive_intent(self, **row) -> bool:
        key = row["dedupe_key"]
        if any(item["dedupe_key"] == key for item in self.intents.values()):
            return False
        row = dict(row)
        row.setdefault("created_at", 0.0)
        row.setdefault("status", "pending")
        self.intents[row["intent_id"]] = row
        return True

    def update_proactive_status(self, intent_id, status, sent_at=None) -> bool:
        row = self.intents.get(intent_id)
        if row is None:
            return False
        row["status"] = status
        if sent_at is not None:
            row["sent_at"] = sent_at
        return True

    def get_proactive_intent(self, intent_id):
        return self.intents.get(intent_id)

    def purge_proactive_intents(self, older_than: float) -> int:
        stale = [
            key
            for key, row in self.intents.items()
            if row.get("created_at", 0.0) < older_than
        ]
        for key in stale:
            self.intents.pop(key, None)
        return len(stale)

    def statuses(self) -> list[str]:
        return [row["status"] for row in self.intents.values()]


class Sender:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, session_id: str, text: str) -> bool:
        self.calls.append((session_id, text))
        return self.ok


class Host:
    def __init__(self, result: bool = True, raises: bool = False) -> None:
        self.result = result
        self.raises = raises
        self.calls = 0

    async def __call__(self, intent) -> bool:
        self.calls += 1
        if self.raises:
            raise RuntimeError("host boom")
        return self.result


def make_cfg(**overrides) -> ProactiveConfig:
    base = load_config(
        {
            "basic": {"timezone": "Asia/Shanghai"},
            "proactive": {"enabled": True},
        }
    ).proactive
    return ProactiveConfig(**{**base.__dict__, **overrides})


def candidate(**overrides) -> pa.Candidate:
    base = dict(
        session_id="s1",
        persona_key="default",
        kind=pa.KIND_PROMISE,
        content_hint="周末一起去看展",
        confidence=0.9,
        reason="pending_promise",
    )
    base.update(overrides)
    return pa.Candidate(**base)


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.now = ts(2026, 12, 5, 12, 0)
        self.store.sessions["s1"] = self.now - 9 * 3600  # 静默 9h，48h 内有活动
        self.cfg = make_cfg()
        self.manager = pa.ProactiveManager(
            self.store, None, self.cfg, clock=lambda: self.now
        )

    def gate(self, cand=None) -> tuple[bool, str]:
        return self.manager.check_gates(cand or candidate(), self.now)

    def test_disabled(self) -> None:
        self.manager = pa.ProactiveManager(
            self.store, None, make_cfg(enabled=False), clock=lambda: self.now
        )
        self.assertEqual(self.gate(), (False, "disabled"))

    def test_platform_filtered(self) -> None:
        self.manager = pa.ProactiveManager(
            self.store,
            None,
            make_cfg(allowed_platforms=("webchat",)),
            clock=lambda: self.now,
        )
        self.assertEqual(
            self.gate(candidate(session_id="qq:FriendMessage:1")),
            (False, "platform_filtered"),
        )

    def test_platform_allowed(self) -> None:
        self.manager = pa.ProactiveManager(
            self.store,
            None,
            make_cfg(allowed_platforms=("webchat",)),
            clock=lambda: self.now,
        )
        self.store.sessions["webchat:FriendMessage:1"] = self.now - 9 * 3600
        self.assertEqual(
            self.gate(candidate(session_id="webchat:FriendMessage:1")),
            (True, "ok"),
        )

    def test_quiet_hours(self) -> None:
        now = ts(2026, 12, 5, 2, 0)
        self.now = now
        self.store.sessions["s1"] = now - 9 * 3600
        self.assertEqual(self.gate(), (False, "quiet_hours"))

    def test_inactive_48h(self) -> None:
        self.store.sessions["s1"] = self.now - 50 * 3600
        self.assertEqual(self.gate(), (False, "inactive"))

    def test_too_recent(self) -> None:
        self.store.sessions["s1"] = self.now - 3600
        self.assertEqual(self.gate(), (False, "too_recent"))

    def test_min_interval(self) -> None:
        self.store.set_meta("proactive:last_sent:s1", self.now - 2 * 3600)
        self.assertEqual(self.gate(), (False, "min_interval"))

    def test_daily_cap(self) -> None:
        self.store.intents["x"] = {
            "intent_id": "x",
            "session_id": "s1",
            "kind": pa.KIND_PROMISE,
            "status": "sent",
            "created_at": pa.day_start(self.now, "Asia/Shanghai") + 60,
            "dedupe_key": "k",
        }
        self.assertEqual(self.gate(), (False, "daily_cap"))

    def test_energy_floor(self) -> None:
        self.manager = pa.ProactiveManager(
            self.store,
            None,
            make_cfg(),
            clock=lambda: self.now,
            character_getter=lambda key: type("S", (), {"energy": 0.1})(),
        )
        self.assertEqual(self.gate(), (False, "energy_floor"))

    def test_low_confidence(self) -> None:
        self.assertEqual(
            self.gate(candidate(confidence=0.1)), (False, "low_confidence")
        )

    def test_dedupe_daily(self) -> None:
        self.store.intents["y"] = {
            "intent_id": "y",
            "session_id": "s1",
            "kind": pa.KIND_PROMISE,
            "status": "pending",
            "created_at": pa.day_start(self.now, "Asia/Shanghai") + 60,
            "dedupe_key": "k2",
        }
        self.assertEqual(self.gate(), (False, "dedupe_daily"))

    def test_pass(self) -> None:
        self.assertEqual(self.gate(), (True, "ok"))


class DeliveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.store = FakeStore()
        self.now = ts(2026, 12, 5, 12, 0)
        self.store.sessions["s1"] = self.now - 9 * 3600
        self.store.relationships.append(
            {
                "session_id": "s1",
                "tension": 0.0,
                "pending_promises": [
                    {"text": "周末一起去看展", "done": False}
                ],
            }
        )

    def manager(self, **kwargs) -> pa.ProactiveManager:
        return pa.ProactiveManager(
            self.store,
            None,
            kwargs.pop("cfg", make_cfg()),
            clock=lambda: self.now,
            **kwargs,
        )

    async def test_self_send_success_then_dedupe(self) -> None:
        sender = Sender(ok=True)
        manager = self.manager(sender=sender)
        first = await manager.run_once(self.now)
        self.assertEqual(first["created"], 1)
        self.assertEqual(first["sent"], 1)
        self.assertEqual(len(sender.calls), 1)
        self.assertIn("周末一起去看展", sender.calls[0][1])
        self.assertEqual(
            self.store.get_meta("proactive:last_sent:s1"), self.now
        )
        second = await manager.run_once(self.now)
        self.assertEqual(second["sent"], 0)
        # 第二次命中的是「两次主动最小间隔」闸门（在去重之前）。
        self.assertEqual(second["skipped"].get("min_interval"), 1)
        self.assertEqual(len(sender.calls), 1)

    async def test_self_send_false_never_calls_platform(self) -> None:
        sender = Sender(ok=True)
        manager = self.manager(cfg=make_cfg(self_send=False), sender=sender)
        summary = await manager.run_once(self.now)
        self.assertEqual(summary["created"], 1)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(sender.calls, [])
        self.assertEqual(self.store.statuses(), ["pending"])

    async def test_host_callback_exception_degrades_to_db(self) -> None:
        sender = Sender(ok=True)
        host = Host(raises=True)
        manager = self.manager(host_dispatch=host, sender=sender)
        summary = await manager.run_once(self.now)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(sender.calls, [])
        self.assertEqual(self.store.statuses(), ["pending"])

    async def test_host_ack_skips_self_send(self) -> None:
        sender = Sender(ok=True)
        host = Host(result=True)
        manager = self.manager(host_dispatch=host, sender=sender)
        summary = await manager.run_once(self.now)
        self.assertEqual(summary["acked"], 1)
        self.assertEqual(sender.calls, [])

    async def test_sender_failure_retries_once_then_skipped(self) -> None:
        sender = Sender(ok=False)
        manager = self.manager(sender=sender)
        summary = await manager.run_once(self.now)
        self.assertEqual(len(sender.calls), 2)  # 首次 + 重试 1 次
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(self.store.statuses(), ["skipped"])

    async def test_daily_cap_simulation_24h(self) -> None:
        sender = Sender(ok=True)
        manager = self.manager(sender=sender)
        sent = 0
        for hour in range(24):
            self.now = ts(2026, 12, 5, 0, 0) + hour * 3600
            self.store.sessions["s1"] = self.now - 9 * 3600
            summary = await manager.run_once(self.now)
            sent += int(summary.get("sent") or 0)
        self.assertLessEqual(sent, 1)
        self.assertEqual(sent, 1)

    async def test_purge_old_intents(self) -> None:
        self.store.intents["old"] = {
            "intent_id": "old",
            "session_id": "s1",
            "kind": "promise",
            "status": "sent",
            "created_at": self.now - 40 * 86400,
            "dedupe_key": "old",
        }
        manager = self.manager(sender=Sender())
        summary = await manager.run_once(self.now)
        self.assertEqual(summary["purged"], 1)


class HelpersTest(unittest.TestCase):
    def test_quiet_hours_parsing(self) -> None:
        cfg = make_cfg()
        self.assertTrue(
            pa.in_quiet_hours(ts(2026, 12, 5, 23, 30), cfg.quiet_hours, cfg.timezone)
        )
        self.assertTrue(
            pa.in_quiet_hours(ts(2026, 12, 5, 7, 59), cfg.quiet_hours, cfg.timezone)
        )
        self.assertFalse(
            pa.in_quiet_hours(ts(2026, 12, 5, 12, 0), cfg.quiet_hours, cfg.timezone)
        )
        self.assertFalse(pa.in_quiet_hours(0, "bad", "Asia/Shanghai"))
        # 作息浮动：08:00 后默认再缓冲 30 分钟。
        self.assertTrue(
            pa.in_quiet_hours(
                ts(2026, 12, 5, 8, 15), cfg.quiet_hours, cfg.timezone, 30
            )
        )
        self.assertFalse(
            pa.in_quiet_hours(
                ts(2026, 12, 5, 8, 31), cfg.quiet_hours, cfg.timezone, 30
            )
        )

    def test_day_start(self) -> None:
        start = pa.day_start(ts(2026, 12, 5, 12, 0), "Asia/Shanghai")
        self.assertEqual(start, ts(2026, 12, 5, 0, 0))

    def test_dedupe_key_is_stable_and_scoped(self) -> None:
        a = pa.dedupe_key("s1", "promise", "x")
        b = pa.dedupe_key("s1", "promise", "x")
        c = pa.dedupe_key("s2", "promise", "x")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_compose_templates(self) -> None:
        def intent(kind: str) -> pa.ProactiveIntent:
            return pa.ProactiveIntent(
                id="1",
                session_id="s",
                persona_key="p",
                kind=kind,
                content_hint="看展",
                due_at=0,
                confidence=1,
                reason="",
                created_at=0,
            )

        self.assertIn("后来怎么样了", pa.compose_message(intent("promise")))
        self.assertIn("进展如何", pa.compose_message(intent("follow_up")))
        self.assertIn("还好吗", pa.compose_message(intent("tension")))

    def test_config_defaults_and_parsing(self) -> None:
        default = load_config({}).proactive
        self.assertTrue(default.enabled)
        self.assertTrue(default.self_send)
        self.assertEqual(
            default.sources, ("promise", "tension", "follow_up", "silence")
        )

        parsed = load_config(
            {
                "proactive": {
                    "enabled": True,
                    "daily_cap": 99,
                    "sources": ["tension", "bogus"],
                    "min_silence_hours": -3,
                    "allowed_platforms": ["webchat"],
                }
            }
        ).proactive
        self.assertTrue(parsed.enabled)
        self.assertEqual(parsed.daily_cap, 10)  # clamp
        self.assertEqual(parsed.sources, ("tension",))
        self.assertEqual(parsed.min_silence_hours, 0)  # clamp
        self.assertEqual(parsed.allowed_platforms, ("webchat",))


class StoreIntentTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()
        self.store.ensure_session("s1")

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def _insert(self, intent_id="i1", key="k1", status_sent: bool = False) -> bool:
        return self.store.insert_proactive_intent(
            intent_id=intent_id,
            session_id="s1",
            persona_key="default",
            kind="promise",
            content_hint="看展",
            due_at=100.0,
            confidence=0.9,
            reason="pending_promise",
            dedupe_key=key,
            created_at=1000.0,
            status="pending",
        )

    def test_insert_dedupe_and_status(self) -> None:
        self.assertTrue(self._insert())
        self.assertFalse(self._insert(intent_id="i2"))  # 唯一键冲突
        self.assertTrue(self._insert(intent_id="i3", key="k2"))
        self.assertEqual(len(self.store.list_proactive_intents()), 2)
        self.assertTrue(self.store.update_proactive_status("i1", "sent", sent_at=2000.0))
        self.assertEqual(self.store.get_proactive_intent("i1")["status"], "sent")

    def test_count_and_daily_helpers(self) -> None:
        self._insert()
        self.store.update_proactive_status("i1", "sent")
        self.assertEqual(self.store.count_proactive_since("s1", 0), 1)
        self.assertEqual(self.store.count_proactive_since("s1", 5000), 0)
        self.assertTrue(self.store.has_proactive_intent("s1", "promise", 0))
        self.assertFalse(self.store.has_proactive_intent("s1", "tension", 0))

    def test_purge(self) -> None:
        self._insert()
        self.assertEqual(self.store.purge_proactive_intents(2000.0), 1)
        self.assertEqual(self.store.list_proactive_intents(), [])


if __name__ == "__main__":
    unittest.main()
