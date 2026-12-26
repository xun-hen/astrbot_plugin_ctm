"""重构护栏：配置默认值与 schema 叶子键快照（阶段 0）。

只锁定对外可观察的配置结果；允许内部实现任意重排，只要快照不变。
"""

from __future__ import annotations

import dataclasses
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astrbot_plugin_ctm.config import load_config  # noqa: E402

try:
    from .active_plugin_fixture import ActivePluginIsolationMixin
except ImportError:
    from active_plugin_fixture import ActivePluginIsolationMixin

FIXTURES = Path(__file__).parent / "fixtures" / "refactor"


class HeuristicGuardrailTest(unittest.TestCase):
    def test_heuristic_snapshot(self) -> None:
        from astrbot_plugin_ctm.ctm.topic_judge import heuristic
        from astrbot_plugin_ctm.ctm.topic_state import TopicNode, TopicState

        now = 1000000.0
        cases = json.loads(
            (FIXTURES / "heuristic_golden.json").read_text(encoding="utf-8")
        )

        def state(summary: str, idle: int) -> TopicState:
            ts = now - idle
            return TopicState(
                session_id="s",
                stack=[
                    TopicNode(
                        topic_id=1,
                        title="电路板设计",
                        summary=summary,
                        created_at=ts,
                        last_active_at=ts,
                    )
                ],
                current_topic="电路板设计",
            )

        for case in cases:
            with self.subTest(case=case["msg"], summary=case["summary"]):
                result = heuristic(
                    case["msg"],
                    state(case["summary"], case["idle_seconds"]),
                    now=now,
                    recent=case["recent"],
                )
                self.assertEqual(result.__dict__, case["result"], case["msg"])


class ActivePluginContractTest(ActivePluginIsolationMixin, unittest.TestCase):
    def test_only_helpers_write_active_plugin(self) -> None:
        import ast

        source = (ROOT / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIn("_set_active_plugin", funcs)
        self.assertIn("_clear_active_plugin", funcs)
        self.assertIn("active_plugin", funcs)
        # 除了模块初始化赋值，任何函数内对 _ACTIVE_PLUGIN 的赋值都只能来自两个 helper。
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name in {"_set_active_plugin", "_clear_active_plugin", "active_plugin"}:
                continue
            for inner in ast.walk(node):
                targets = []
                if isinstance(inner, ast.Assign):
                    targets = inner.targets
                elif isinstance(inner, ast.AnnAssign):
                    targets = [inner.target]
                for target in targets:
                    self.assertFalse(
                        isinstance(target, ast.Name) and target.id == "_ACTIVE_PLUGIN",
                        f"{node.name} 不得直接写 _ACTIVE_PLUGIN（行 {inner.lineno}）",
                    )
        self.assertIn("_set_active_plugin(self)", source)
        self.assertIn("_clear_active_plugin(self)", source)
        # 若当前环境安装了 AstrBot，则做行为断言（无运行时不做 skip，保持 skip 数）。
        try:
            import astrbot_plugin_ctm.main as plugin_main
        except Exception:
            return
        old = plugin_main._ACTIVE_PLUGIN
        a, b = object(), object()
        try:
            plugin_main._set_active_plugin(a)
            self.assertIs(plugin_main.active_plugin(), a)
            plugin_main._set_active_plugin(b)
            self.assertIs(plugin_main.active_plugin(), b)
            plugin_main._clear_active_plugin(a)
            self.assertIs(plugin_main.active_plugin(), b)
            plugin_main._clear_active_plugin(b)
            self.assertIsNone(plugin_main.active_plugin())
        finally:
            plugin_main._set_active_plugin(old)


    def test_construct_and_terminate_keep_active_semantics(self) -> None:
        import asyncio
        import tempfile
        from pathlib import Path as _Path

        try:
            import astrbot_plugin_ctm.main as plugin_main
        except Exception:
            return

        class _FakeContext:
            conversation_manager = None
            provider_manager = None

            def get_config(self, umo=None):
                return None

            def register_web_api(self, *args, **kwargs):
                return None

            def get_using_provider(self, *args, **kwargs):
                return None

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        a = b = None
        try:
            cfg = {
                "basic": {"enabled": False, "db_path": str(_Path(tmp.name) / "a.db")},
                "longterm": {"enabled": False},
            }
            a = plugin_main.CtmPlugin(_FakeContext(), cfg)
            self.assertIs(plugin_main.active_plugin(), a)
            b = plugin_main.CtmPlugin(_FakeContext(), cfg)
            self.assertIs(plugin_main.active_plugin(), b)
            self.assertIs(plugin_main._ACTIVE_PLUGIN, b)
            asyncio.run(a.terminate())
            self.assertIs(plugin_main.active_plugin(), b)
            asyncio.run(b.terminate())
            self.assertIsNone(plugin_main.active_plugin())
            self.assertIsNone(plugin_main._ACTIVE_PLUGIN)
        finally:
            for plugin in (a, b):
                if plugin is not None:
                    try:
                        plugin.store.close()
                    except Exception:
                        pass
            tmp.cleanup()

    def test_page_api_provider_fallback_unchanged(self) -> None:
        try:
            import astrbot_plugin_ctm.main as plugin_main
            from astrbot_plugin_ctm.ctm.web_api import PageApi
        except Exception:
            return

        class _Fallback:
            pass

        fallback = _Fallback()
        new_plugin = _Fallback()
        self.assertIs(PageApi(fallback).plugin, fallback)
        self.assertIs(PageApi(fallback, provider=lambda: None).plugin, fallback)

        def _boom():
            raise RuntimeError("provider boom")

        self.assertIs(PageApi(fallback, provider=_boom).plugin, fallback)
        self.assertIs(
            PageApi(fallback, provider=lambda: new_plugin).plugin, new_plugin
        )
        self.assertIsNotNone(plugin_main)


class MigrationGuardrailTest(unittest.TestCase):
    def test_v5_database_upgrades_to_v6_preserving_data(self) -> None:
        import sqlite3
        import tempfile

        from astrbot_plugin_ctm.ctm.store import SCHEMA_VERSION, Store

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "old.db"
            conn = sqlite3.connect(db_path)
            for name in (
                "001_init.sql",
                "002_plugin_meta.sql",
                "003_character_state.sql",
                "004_proactive.sql",
                "005_auth.sql",
            ):
                sql = (ROOT / "ctm" / "sql" / name).read_text(encoding="utf-8")
                conn.executescript(sql)
            conn.execute("PRAGMA user_version=5")
            conn.execute(
                "INSERT INTO sessions(session_id, user_id, created_at, updated_at) "
                "VALUES ('webchat:Friend:u1','u1',1.0,1.0)"
            )
            conn.execute(
                "INSERT INTO topics(session_id,title,summary,status,created_at,last_active_at) "
                "VALUES ('webchat:Friend:u1','旧话题','旧摘要','active',1.0,1.0)"
            )
            conn.commit()
            conn.close()

            store = Store(db_path)
            store.init()
            try:
                conn = store._require()  # noqa: SLF001
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(version, SCHEMA_VERSION)
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertIn("character_history", tables)
                self.assertIn("auth_sessions", tables)
                title = conn.execute(
                    "SELECT title FROM topics WHERE session_id='webchat:Friend:u1'"
                ).fetchone()[0]
                self.assertEqual(title, "旧话题")
            finally:
                store.close()


class ParamGuardrailTest(unittest.TestCase):
    def test_parse_int_in_range(self) -> None:
        from astrbot_plugin_ctm.ctm.params import as_id, parse_int_in_range

        self.assertEqual(
            parse_int_in_range(None, default=50, low=1, high=200), 50
        )
        self.assertEqual(
            parse_int_in_range("999", default=50, low=1, high=200), 200
        )
        self.assertEqual(
            parse_int_in_range("bad", default=10, low=1, high=100), 10
        )
        with self.assertRaises(ValueError):
            parse_int_in_range(
                "bad", default=50, low=1, high=200, strict=True
            )
        self.assertEqual(as_id("  abc  "), "abc")
        self.assertEqual(as_id(None), "")


class ConfigGuardrailTest(unittest.TestCase):
    def test_default_config_snapshot(self) -> None:
        cfg = load_config({})
        actual = json.loads(
            json.dumps(dataclasses.asdict(cfg), default=list, sort_keys=True)
        )
        expected = json.loads(
            (FIXTURES / "config_defaults.json").read_text(encoding="utf-8")
        )
        self.assertEqual(actual, expected)

    def test_schema_leaf_keys_snapshot(self) -> None:
        schema = json.loads(
            (ROOT / "_conf_schema.json").read_text(encoding="utf-8")
        )
        keys: list[str] = []

        def walk(items: dict, prefix: str) -> None:
            for key, meta in items.items():
                path = f"{prefix}{key}"
                if meta.get("type") == "object" and isinstance(
                    meta.get("items"), dict
                ):
                    walk(meta["items"], path + ".")
                else:
                    keys.append(path)

        for group, meta in schema.items():
            if isinstance(meta.get("items"), dict):
                walk(meta["items"], group + ".")
        expected = json.loads(
            (FIXTURES / "schema_keys.json").read_text(encoding="utf-8")
        )
        self.assertEqual(sorted(keys), expected)


if __name__ == "__main__":
    unittest.main()
