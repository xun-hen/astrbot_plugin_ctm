"""M1 角色状态层单测：演进数学、persona 隔离、迁移、注入段（纯标准库优先）。"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import CharacterConfig, load_config  # noqa: E402
from astrbot_plugin_ctm.ctm import character as ch  # noqa: E402
from astrbot_plugin_ctm.ctm.store import SCHEMA_VERSION, Store  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")


def ts(*args: int) -> float:
    """按 Asia/Shanghai 本地时间造时间戳。"""
    return datetime(*args, tzinfo=TZ).timestamp()


def cfg(**overrides) -> CharacterConfig:
    """基于默认配置做局部覆盖。"""
    return replace(CharacterConfig(timezone="Asia/Shanghai"), **overrides)


class AdvanceTest(unittest.TestCase):
    def test_sleep_recovery_and_awake_decay(self) -> None:
        start = ts(2026, 12, 5, 23, 0)
        end = ts(2026, 12, 6, 8, 0)  # 23:00 → 08:00，睡眠窗口 23:30–07:00 共 7.5h
        state = ch.CharacterState(persona_key="p", energy=0.4, mood=0.55, updated_at=start)
        out = ch.advance(
            state,
            end,
            cfg(
                energy_sleep_recover_per_hour=0.05,
                energy_decay_per_hour=0.1,
                sleep_fuzz_minutes=0,
            ),
        )
        # 清醒 1.5h：-0.15；睡眠 7.5h：+0.375
        self.assertAlmostEqual(out.energy, 0.4 - 0.15 + 0.375, places=6)
        self.assertEqual(out.updated_at, end)
        self.assertTrue(any("睡眠恢复" in reason for reason in out.reasons))

    def test_clamp_to_zero_and_one(self) -> None:
        start = ts(2026, 12, 5, 9, 0)
        low = ch.CharacterState(persona_key="p", energy=0.01, updated_at=start)
        out = ch.advance(low, start + 10 * 3600, cfg(energy_decay_per_hour=1.0))
        self.assertGreaterEqual(out.energy, 0.0)
        high = ch.CharacterState(persona_key="p", energy=0.99, updated_at=ts(2026, 12, 5, 23, 30))
        out = ch.advance(
            high,
            ts(2026, 12, 6, 7, 0),
            cfg(energy_sleep_recover_per_hour=1.0),
        )
        self.assertLessEqual(out.energy, 1.0)

    def test_mood_regresses_to_baseline(self) -> None:
        start = ts(2026, 12, 5, 10, 0)
        state = ch.CharacterState(persona_key="p", mood=1.0, updated_at=start)
        out = ch.advance(
            state,
            start + 10 * 3600,
            cfg(mood_baseline=0.55, mood_regress_per_hour=0.1),
        )
        expected = 0.55 + 0.45 * pow(2.718281828459045, -1.0)
        self.assertAlmostEqual(out.mood, expected, places=3)

    def test_clock_rollback_is_noop(self) -> None:
        state = ch.CharacterState(persona_key="p", energy=0.5, updated_at=100.0)
        out = ch.advance(state, 50.0, cfg())
        self.assertEqual(out, state)

    def test_fuzzy_sleep_edges_count_half(self) -> None:
        hours = ch.fuzzy_sleep_hours(
            ts(2026, 12, 5, 22, 30),
            ts(2026, 12, 5, 23, 30),
            cfg(sleep_fuzz_minutes=60),
        )
        # 22:30–23:30 全在缓冲区内（核心窗口 23:30 才开始），按 50% 计。
        self.assertAlmostEqual(hours, 0.5, places=6)

    def test_sleep_overlap_across_midnight(self) -> None:
        hours = ch.sleep_overlap_hours(
            ts(2026, 12, 5, 22, 0), ts(2026, 12, 6, 2, 0), cfg()
        )
        self.assertAlmostEqual(hours, 2.5, places=6)  # 23:30–02:00


class ApplyTurnTest(unittest.TestCase):
    def test_deep_night_penalty_and_negative_mood(self) -> None:
        state = ch.CharacterState(persona_key="p", energy=0.5, mood=0.55, updated_at=0)
        signal = type("S", (), {"emotion_score": -0.5, "text": "今天好累"})()
        out = ch.apply_turn(
            state, signal, None, cfg(), now=ts(2026, 12, 6, 1, 0)
        )
        self.assertAlmostEqual(out.energy, 0.48, places=6)
        self.assertAlmostEqual(out.mood, 0.55 - 0.04 * 0.5, places=6)
        self.assertIn("深夜", " ".join(out.reasons))

    def test_long_message_costs_energy(self) -> None:
        state = ch.CharacterState(persona_key="p", energy=0.5, updated_at=0)
        signal = type("S", (), {"emotion_score": 0.0, "text": "啊" * 500})()
        out = ch.apply_turn(
            state, signal, None, cfg(), now=ts(2026, 12, 5, 12, 0)
        )
        self.assertAlmostEqual(out.energy, 0.49, places=6)

    def test_reasons_keep_last_three(self) -> None:
        state = ch.CharacterState(
            persona_key="p",
            energy=0.5,
            mood=0.5,
            updated_at=0,
            reasons=("a", "b", "c"),
        )
        out = ch.apply_turn(
            state,
            type("S", (), {"emotion_score": -1.0, "text": "x"})(),
            None,
            cfg(),
            now=ts(2026, 12, 6, 2, 0),
        )
        self.assertEqual(len(out.reasons), 3)
        self.assertEqual(out.reasons[-2], "深夜 -0.02")
        self.assertEqual(out.reasons[-1], "负面情绪")


class TimeContextTest(unittest.TestCase):
    def test_labels(self) -> None:
        mapping = {
            (3, 0): "深夜",
            (6, 0): "清晨",
            (9, 0): "上午",
            (12, 0): "午休",
            (15, 0): "下午",
            (20, 0): "晚上",
        }
        for (hour, minute), label in mapping.items():
            now = ts(2026, 12, 5, hour, minute)
            text = ch.time_context(now, now, cfg())
            self.assertTrue(text.startswith(label), f"{hour}:00 → {text}")

    def test_gap_phrases(self) -> None:
        now = ts(2026, 12, 5, 12, 0)
        self.assertIn("刚聊过", ch.time_context(now, now - 60, cfg()))
        self.assertIn("隔了一天多", ch.time_context(now, now - 30 * 3600, cfg()))
        self.assertIn("好久没聊", ch.time_context(now, now - 100 * 3600, cfg()))


class SegmentTest(unittest.TestCase):
    def test_segment_respects_max_chars(self) -> None:
        state = ch.CharacterState(
            persona_key="p", energy=0.32, mood=0.55, updated_at=ts(2026, 12, 5, 12, 0)
        )
        text = ch.format_segment(state, ts(2026, 12, 5, 12, 0), cfg())
        self.assertLessEqual(len(text), 60)
        self.assertIn("精力", text)
        self.assertIn("心情", text)

    def test_segment_trimmed_to_limit(self) -> None:
        state = ch.CharacterState(persona_key="p", energy=0.1, mood=0.1, updated_at=0)
        text = ch.format_segment(
            state, ts(2026, 12, 5, 12, 0), cfg(max_inject_chars=10)
        )
        self.assertEqual(len(text), 10)


class ConfigTest(unittest.TestCase):
    def test_character_defaults_and_parsing(self) -> None:
        default = load_config({}).character
        self.assertTrue(default.enabled)
        self.assertAlmostEqual(default.energy_decay_per_hour, 0.02)
        self.assertTrue(default.inject)
        self.assertEqual(default.max_inject_chars, 60)
        self.assertEqual(default.sleep_start, "23:30")

        parsed = load_config(
            {
                "basic": {"timezone": "UTC"},
                "character": {
                    "enabled": True,
                    "max_inject_chars": 1000,
                    "energy_decay_per_hour": -1,
                    "sleep_start": "22:00",
                },
            }
        ).character
        self.assertTrue(parsed.enabled)
        self.assertEqual(parsed.max_inject_chars, 500)  # clamp 上限
        self.assertEqual(parsed.energy_decay_per_hour, 0.0)  # clamp 下限
        self.assertEqual(parsed.sleep_start, "22:00")
        self.assertEqual(parsed.timezone, "UTC")


class StoreCharacterTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(Path(self._tmp.name) / "ctm.db")
        self.store.init()

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_persona_isolation(self) -> None:
        self.store.save_character(
            "alice", energy=0.9, mood=0.8, updated_at=1.0, reasons=["a"]
        )
        self.store.save_character(
            "bob", energy=0.2, mood=0.3, updated_at=2.0, reasons=["b"]
        )
        alice = self.store.load_character("alice")
        bob = self.store.load_character("bob")
        self.assertEqual(alice["energy"], 0.9)
        self.assertEqual(bob["energy"], 0.2)
        self.assertEqual(alice["reasons"], ["a"])
        self.assertEqual(len(self.store.list_characters()), 2)

    def test_upsert_and_clamp(self) -> None:
        self.store.save_character("p", energy=2.0, mood=-1.0, updated_at=1.0)
        row = self.store.load_character("p")
        self.assertEqual(row["energy"], 1.0)
        self.assertEqual(row["mood"], 0.0)
        self.store.save_character("p", energy=0.5, mood=0.5, updated_at=2.0)
        self.assertEqual(self.store.load_character("p")["energy"], 0.5)

    def test_history_is_sampled_once_per_minute(self) -> None:
        self.store.save_character("p", energy=0.5, mood=0.5, updated_at=1000.0)
        self.store.save_character("p", energy=0.6, mood=0.6, updated_at=1030.0)
        self.store.save_character("p", energy=0.7, mood=0.7, updated_at=1100.0)
        rows = self.store.character_history("p", since=0)
        self.assertEqual([round(row["energy"], 2) for row in rows], [0.5, 0.7])

    def test_reasons_trimmed_to_three(self) -> None:
        self.store.save_character(
            "p", energy=0.5, mood=0.5, updated_at=1.0, reasons=["1", "2", "3", "4"]
        )
        self.assertEqual(self.store.load_character("p")["reasons"], ["2", "3", "4"])


class MigrationTest(unittest.TestCase):
    def _make_v2_db(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        for name in ("001_init.sql", "002_plugin_meta.sql"):
            conn.executescript((ROOT / "ctm" / "sql" / name).read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        conn.close()

    def test_v2_upgrades_to_latest_with_both_tables(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        path = Path(tmp.name) / "old.db"
        try:
            self._make_v2_db(path)
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO sessions(session_id, created_at, updated_at) VALUES ('old', 1, 1)"
            )
            conn.commit()
            conn.close()
            store = Store(path)
            store.init()
            version = store._require().execute("PRAGMA user_version").fetchone()[0]  # noqa: SLF001
            self.assertEqual(version, SCHEMA_VERSION)
            names = {
                row[0]
                for row in store._require()  # noqa: SLF001
                .execute("SELECT name FROM sqlite_master WHERE type='table'")
                .fetchall()
            }
            self.assertIn("character_state", names)
            self.assertIn("proactive_intents", names)
            self.assertIn("local_accounts", names)
            self.assertIn("auth_sessions", names)
            self.assertIn("character_history", names)
            self.assertEqual(store.stats()["sessions"], 1)
            store.close()
        finally:
            tmp.cleanup()

    def test_init_is_idempotent(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        path = Path(tmp.name) / "fresh.db"
        try:
            store = Store(path)
            store.init()
            store.init()
            version = store._require().execute("PRAGMA user_version").fetchone()[0]  # noqa: SLF001
            self.assertEqual(version, SCHEMA_VERSION)
            store.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
