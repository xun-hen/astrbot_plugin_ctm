"""SQLite 持久层：整个插件唯一的 SQL 出入口（纯标准库）。

线程模型：单连接 + `threading.Lock` 串行化；写集中在 Archiver 单 worker，
读是短查询。时间统一 Unix 秒。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = 7
SCHEMA_DIR = Path(__file__).with_name("sql")
#: 按版本号升序的迁移脚本；migrate() 只执行比当前 user_version 新的那些。
MIGRATIONS = (
    (1, "001_init.sql"),
    (2, "002_plugin_meta.sql"),
    (3, "003_character_state.sql"),
    (4, "004_proactive.sql"),
    (5, "005_auth.sql"),
    (6, "006_character_history.sql"),
    (7, "007_persona.sql"),
)


def dumps(value: Any) -> str:
    """紧凑 JSON 序列化（中文不转义）。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(text: str | None, default: Any) -> Any:
    """容错 JSON 反序列化。"""
    if not text:
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


class Store:
    """SQLite 门面。"""

    def __init__(self, db_path: Path) -> None:
        """初始化（不连接）。

        Args:
            db_path: 数据库绝对路径。
        """
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ 生命周期
    def init(self) -> None:
        """建立连接并应用迁移。"""
        with self._lock:
            if self._conn is not None:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            # busy_timeout 必须在切 WAL 之前设置，否则热重载时旧实例还占着库，
            # `PRAGMA journal_mode=WAL` 会立刻抛 database is locked，
            # 新实例就卡在"库不可用"状态（真机踩过）。
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            for attempt in range(3):
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or attempt >= 2:
                        conn.close()
                        raise
                    time.sleep(0.2 * (attempt + 1))
            self._conn = conn
            self.migrate()
        # 数据迁移要在锁外调用（migrate_popped_topics 自己加锁）。
        try:
            self.migrate_popped_topics()
        except sqlite3.Error:
            pass

    def migrate_popped_topics(self) -> int:
        """把历史上被错误置为 `popped` 的话题迁回 `archived`（幂等）。

        v0.8.0-preview.1/.2 的回溯弹栈会写 `popped`，但没有任何读取方，且
        `list_topics()` 默认只查 active/archived，导致这些真实话题在状态页和
        `/ctm topics` 里凭空消失（真机 9 条）。这里一次性改回 `archived`。

        Returns:
            被迁移的行数。
        """
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "UPDATE topics SET status = 'archived' WHERE status = 'popped'"
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    def cleanup_command_topics(
        self, names: Sequence[str] = ("ctm", "topicweave", "话题织机")
    ) -> int:
        """把"标题是指令残句"的话题归档，并从话题栈里移除（v0.8.6）。

        AstrBot 会先剥掉唤醒前缀，`/ctm doctor` 到插件里是 `ctm doctor`；v0.8.5 之前
        这类消息会被当成普通消息建话题，真机上留下 `ctm purge webcha…` / `ctm doctor`
        这样的 active 话题，导致每轮召回都拿命令残句算相关性（2026-12-02 报告 P1-1）。

        Args:
            names: 指令名（小写比较，首个 token 命中即视为指令残句）。

        Returns:
            被清理的话题数。
        """
        prefixes = {str(name).lower() for name in names if name}
        if not prefixes:
            return 0
        cleaned = 0
        with self._lock:
            conn = self._require()
            # 只处理"还在生效"的：active，或虽然 archived 但仍挂在话题栈上的
            # （第二次启动时已清理过的不再重复处理，保证幂等）。
            rows = conn.execute(
                "SELECT id, session_id, title FROM topics "
                "WHERE status = 'active' "
                "OR id IN (SELECT topic_id FROM topic_stack)"
            ).fetchall()
            for row in rows:
                title = str(row["title"] or "").strip().lower()
                parts = title.split()
                if not parts or parts[0] not in prefixes:
                    continue
                conn.execute(
                    "UPDATE topics SET status = 'archived' WHERE id = ?",
                    (row["id"],),
                )
                conn.execute(
                    "DELETE FROM topic_stack WHERE topic_id = ?", (row["id"],)
                )
                cleaned += 1
            if cleaned:
                conn.commit()
        return cleaned

    def max_topic_stack_depth(self) -> int:
        """返回所有会话里最深的话题栈层数（自检用）。"""
        with self._lock:
            row = self._require().execute(
                "SELECT COALESCE(MAX(c), 0) AS depth FROM "
                "(SELECT COUNT(*) AS c FROM topic_stack GROUP BY session_id)"
            ).fetchone()
        return int(row["depth"] or 0) if row is not None else 0

    def prune_topic_stacks(self, limit: int) -> int:
        """把每个会话的话题栈裁到最近 `limit` 层，返回删除的行数。

        软切只压栈不出栈，旧库可能已经堆到十几层；`load()` 会在内存里截断，
        但库里的行要等下一次保存才收敛。启动时先裁一次，`/ctm doctor` 的栈深
        才不会一直报超限。

        Args:
            limit: 每个会话保留的最大层数。

        Returns:
            删除的行数。
        """
        if limit < 1:
            return 0
        removed = 0
        with self._lock:
            conn = self._require()
            sessions = conn.execute(
                "SELECT session_id FROM topic_stack GROUP BY session_id HAVING COUNT(*) > ?",
                (int(limit),),
            ).fetchall()
            for row in sessions:
                session_id = row["session_id"]
                keep = [
                    item["topic_id"]
                    for item in conn.execute(
                        "SELECT topic_id FROM topic_stack WHERE session_id = ? "
                        "ORDER BY position DESC LIMIT ?",
                        (session_id, int(limit)),
                    ).fetchall()
                ]
                placeholders = ",".join("?" for _ in keep)
                cursor = conn.execute(
                    f"DELETE FROM topic_stack WHERE session_id = ? "
                    f"AND topic_id NOT IN ({placeholders})",
                    (session_id, *keep),
                )
                removed += int(cursor.rowcount or 0)
            conn.commit()
        return removed

    def migrate(self) -> None:
        """按 `PRAGMA user_version` 应用 DDL（逐版本迁移，幂等）。"""
        conn = self._require()
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current > SCHEMA_VERSION:
            raise sqlite3.Error(
                f"database schema {current} is newer than code {SCHEMA_VERSION}"
            )
        for version, name in MIGRATIONS:
            if current >= version:
                continue
            script = (SCHEMA_DIR / name).read_text(encoding="utf-8")
            conn.executescript(script)
            conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()

    def close(self) -> None:
        """checkpoint 后关闭连接；幂等。"""
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._conn.close()
            self._conn = None

    def checkpoint(self) -> None:
        """手动 WAL checkpoint。"""
        with self._lock:
            try:
                self._require().execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass

    def health(self) -> dict[str, Any]:
        """健康检查。"""
        with self._lock:
            if self._conn is None:
                return {"ok": False, "error": "not_initialized", "path": str(self._path)}
            try:
                self._conn.execute("SELECT 1").fetchone()
                tables = self._conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
                ).fetchone()[0]
                size = self._path.stat().st_size if self._path.exists() else 0
                return {
                    "ok": True,
                    "path": str(self._path),
                    "size_bytes": size,
                    "tables": int(tables),
                }
            except sqlite3.Error as exc:
                return {"ok": False, "error": str(exc), "path": str(self._path)}

    # ------------------------------------------------------------------ sessions
    def ensure_session(self, session_id: str, user_id: str = "") -> None:
        """确保会话行存在（幂等）。"""
        now = self._now()
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO sessions(session_id, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at
                """,
                (session_id, user_id, now, now),
            )
            conn.commit()

    def load_session_state(self, session_id: str) -> dict[str, Any]:
        """读取会话级话题状态。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM session_state WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return {
                "turns_since_switch": 0,
                "last_switch_at": 0.0,
                "soft_boundary_pending": False,
            }
        data = self._row_to_dict(row)
        data["soft_boundary_pending"] = bool(data.get("soft_boundary_pending"))
        return data

    def save_session_state(
        self,
        session_id: str,
        *,
        turns_since_switch: int,
        last_switch_at: float,
        soft_boundary_pending: bool,
    ) -> None:
        """写入会话级话题状态（UPSERT）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO session_state(
                  session_id, turns_since_switch, last_switch_at,
                  soft_boundary_pending, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                  turns_since_switch=excluded.turns_since_switch,
                  last_switch_at=excluded.last_switch_at,
                  soft_boundary_pending=excluded.soft_boundary_pending,
                  updated_at=excluded.updated_at
                """,
                (
                    session_id,
                    int(turns_since_switch),
                    float(last_switch_at),
                    1 if soft_boundary_pending else 0,
                    self._now(),
                ),
            )
            conn.commit()

    # ------------------------------------------------------------------ topics
    def create_topic(
        self,
        session_id: str,
        title: str,
        summary: str = "",
        topic_key: str | None = None,
    ) -> int:
        """新建话题，返回主键。"""
        self.ensure_session(session_id)
        now = self._now()
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                """
                INSERT INTO topics(
                  session_id, topic_key, title, summary, status,
                  created_at, last_active_at
                ) VALUES (?, ?, ?, ?, 'active', ?, ?)
                """,
                (session_id, topic_key, title, summary, now, now),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def update_topic(
        self,
        topic_id: int,
        *,
        title: str | None = None,
        summary: str | None = None,
        status: str | None = None,
        last_active_at: float | None = None,
    ) -> None:
        """按需更新话题字段。"""
        values: dict[str, Any] = {}
        if title is not None:
            values["title"] = title
        if summary is not None:
            values["summary"] = summary
        if status is not None:
            values["status"] = status
        if last_active_at is not None:
            values["last_active_at"] = float(last_active_at)
        if not values:
            return
        assignments = ", ".join(f"{key}=:{key}" for key in values)
        values["topic_id"] = topic_id
        with self._lock:
            conn = self._require()
            conn.execute(f"UPDATE topics SET {assignments} WHERE id=:topic_id", values)
            conn.commit()

    def get_topic(self, topic_id: int) -> dict[str, Any] | None:
        """按主键取话题。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM topics WHERE id = ?", (topic_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_topics(
        self,
        session_id: str,
        *,
        limit: int = 10,
        statuses: Sequence[str] = ("active", "archived", "popped"),
    ) -> list[dict[str, Any]]:
        """列出会话的最近话题。

        默认带上 `popped`：旧版本回溯时写过这个状态而没有任何读取方，若不让它
        出现在列表里，被回溯弹下的话题就会从状态页/`/ctm topics` 里消失
        （v0.8.0-preview.3 起新数据不再写 `popped`，这里只为兼容旧库）。
        """
        statuses = tuple(statuses)
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self._require().execute(
                f"""
                SELECT * FROM topics
                WHERE session_id = ? AND status IN ({placeholders})
                ORDER BY last_active_at DESC LIMIT ?
                """,
                (session_id, *statuses, limit),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def load_topic_stack(self, session_id: str) -> list[dict[str, Any]]:
        """读取话题栈（position 升序）。"""
        with self._lock:
            rows = self._require().execute(
                """
                SELECT t.*, s.position AS position
                FROM topic_stack s JOIN topics t ON t.id = s.topic_id
                WHERE s.session_id = ? ORDER BY s.position ASC
                """,
                (session_id,),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def save_topic_stack(self, session_id: str, topic_ids: Sequence[int]) -> None:
        """整体替换话题栈（先删后插，事务）。"""
        with self._lock:
            conn = self._require()
            try:
                conn.execute("BEGIN")
                conn.execute("DELETE FROM topic_stack WHERE session_id = ?", (session_id,))
                for position, topic_id in enumerate(topic_ids):
                    conn.execute(
                        """
                        INSERT INTO topic_stack(session_id, position, topic_id, pushed_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (session_id, position, int(topic_id), self._now()),
                    )
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                raise

    # ------------------------------------------------------------------ memories
    def insert_memory(
        self,
        *,
        session_id: str,
        memory_type: str,
        content: str,
        keywords: Sequence[str] = (),
        salience: float = 0.0,
        importance: float = 0.5,
        confidence: float = 1.0,
        source_turn_id: str | None = None,
    ) -> int:
        """插入一条记忆，返回主键。"""
        self.ensure_session(session_id)
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                """
                INSERT INTO memories(
                  session_id, type, content, keywords, emotional_salience,
                  importance, confidence, created_at, source_turn_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    memory_type,
                    content,
                    dumps(list(keywords)),
                    float(salience),
                    float(importance),
                    float(confidence),
                    self._now(),
                    source_turn_id,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def migrate_memory_session(
        self, source_session_id: str, target_session_id: str
    ) -> int:
        """把旧会话的短期记忆复制到共享目标 session（按 type+content+turn 去重，幂等）。"""
        source = str(source_session_id or "")
        target = str(target_session_id or "")
        if not source or not target or source == target:
            return 0
        self.ensure_session(target)
        inserted = 0
        with self._lock:
            conn = self._require()
            rows = conn.execute(
                "SELECT * FROM memories WHERE session_id = ?", (source,)
            ).fetchall()
            for row in rows:
                exists = conn.execute(
                    "SELECT 1 FROM memories WHERE session_id = ? AND type = ? "
                    "AND content = ? AND COALESCE(source_turn_id, '') = "
                    "COALESCE(?, '') LIMIT 1",
                    (
                        target,
                        row["type"],
                        row["content"],
                        row["source_turn_id"],
                    ),
                ).fetchone()
                if exists is not None:
                    continue
                conn.execute(
                    """
                    INSERT INTO memories(
                      session_id, type, content, keywords, emotional_salience,
                      importance, confidence, created_at, last_recalled_at,
                      recall_count, corrected_count, source_turn_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target,
                        row["type"],
                        row["content"],
                        row["keywords"],
                        row["emotional_salience"],
                        row["importance"],
                        row["confidence"],
                        row["created_at"],
                        row["last_recalled_at"],
                        row["recall_count"],
                        row["corrected_count"],
                        row["source_turn_id"],
                    ),
                )
                inserted += 1
            if inserted:
                conn.commit()
        return inserted

    def recent_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        """最近活跃会话（供 /ctm sessions 查看会话 ID；只读）。"""
        with self._lock:
            rows = self._require().execute(
                "SELECT session_id, user_id, updated_at FROM sessions "
                "ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def fetch_memories(
        self,
        session_id: str,
        memory_types: Sequence[str],
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """按类型粗筛记忆候选。"""
        rows: list[dict[str, Any]] = []
        with self._lock:
            conn = self._require()
            for memory_type in memory_types:
                fetched = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE session_id = ? AND type = ?
                    ORDER BY importance DESC, created_at DESC LIMIT ?
                    """,
                    (session_id, memory_type, limit),
                ).fetchall()
                for row in fetched:
                    data = self._row_to_dict(row)
                    data["keywords"] = self._decode_keywords(row["keywords"])
                    rows.append(data)
        return rows

    def mark_recalled(
        self, memory_ids: Sequence[int], *, at: float | None = None
    ) -> None:
        """更新召回时间与次数。"""
        ids = [int(memory_id) for memory_id in memory_ids]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            conn = self._require()
            conn.execute(
                f"""
                UPDATE memories
                SET last_recalled_at = ?, recall_count = recall_count + 1
                WHERE id IN ({placeholders})
                """,
                (self._now() if at is None else float(at), *ids),
            )
            conn.commit()

    def adjust_importance(self, memory_id: int, delta: float) -> None:
        """调整重要度（裁剪到 [0,1]）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                UPDATE memories
                SET importance = MAX(0.0, MIN(1.0, importance + ?))
                WHERE id = ?
                """,
                (float(delta), int(memory_id)),
            )
            conn.commit()

    def mark_corrected(self, memory_id: int) -> None:
        """记录一次用户纠正：计数 +1、重要度 -0.1。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                UPDATE memories
                SET corrected_count = corrected_count + 1,
                    importance = MAX(0.0, importance - 0.1)
                WHERE id = ?
                """,
                (int(memory_id),),
            )
            conn.commit()

    def delete_memory(self, memory_id: int) -> bool:
        """删除一条记忆。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
            conn.commit()
        return bool(cursor.rowcount)

    def update_memory_content(self, memory_id: int, content: str) -> None:
        """人工修正记忆正文。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                "UPDATE memories SET content = ? WHERE id = ?",
                (content, int(memory_id)),
            )
            conn.commit()

    # ------------------------------------------------------------------ relationship
    def load_relationship(self, session_id: str) -> dict[str, Any] | None:
        """读取关系状态行。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM relationship_state WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        data = self._row_to_dict(row)
        data["pending_promises"] = loads(row["pending_promises"], [])
        return data

    def save_relationship(
        self,
        session_id: str,
        *,
        intimacy: float,
        tension: float,
        pending_promises: Sequence[dict[str, Any]],
    ) -> None:
        """写入关系状态（UPSERT）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO relationship_state(
                  session_id, intimacy, tension, pending_promises, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                  intimacy=excluded.intimacy,
                  tension=excluded.tension,
                  pending_promises=excluded.pending_promises,
                  updated_at=excluded.updated_at
                """,
                (
                    session_id,
                    max(0.0, min(1.0, float(intimacy))),
                    max(0.0, min(1.0, float(tension))),
                    dumps(list(pending_promises)),
                    self._now(),
                ),
            )
            conn.commit()

    # ------------------------------------------------------------------ 角色状态（M1）
    def load_character(self, persona_key: str) -> dict[str, Any] | None:
        """读取一个 persona 的角色状态；不存在返回 None。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM character_state WHERE persona_key = ?",
                (persona_key,),
            ).fetchone()
        if row is None:
            return None
        data = self._row_to_dict(row)
        data["reasons"] = loads(row["reasons_json"], [])
        data["extra"] = loads(row["extra_json"], {})
        return data

    def save_character(
        self,
        persona_key: str,
        *,
        energy: float,
        mood: float,
        updated_at: float,
        reasons: Sequence[str] = (),
        extra: dict[str, Any] | None = None,
    ) -> None:
        """写入角色状态（UPSERT，clamp 到 0..1）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO character_state(
                  persona_key, energy, mood, updated_at, reasons_json, extra_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(persona_key) DO UPDATE SET
                  energy=excluded.energy,
                  mood=excluded.mood,
                  updated_at=excluded.updated_at,
                  reasons_json=excluded.reasons_json,
                  extra_json=excluded.extra_json
                """,
                (
                    persona_key,
                    max(0.0, min(1.0, float(energy))),
                    max(0.0, min(1.0, float(mood))),
                    float(updated_at),
                    dumps(list(reasons)[-3:]),
                    dumps(dict(extra or {})),
                ),
            )
            # 历史采样：每 persona 每分钟最多一条，保留 7 天（供 24h 曲线）。
            last = conn.execute(
                "SELECT at FROM character_history WHERE persona_key = ? "
                "ORDER BY at DESC LIMIT 1",
                (persona_key,),
            ).fetchone()
            if last is None or float(updated_at) - float(last["at"]) >= 60.0:
                conn.execute(
                    "INSERT OR REPLACE INTO character_history("
                    "persona_key, at, energy, mood) VALUES (?, ?, ?, ?)",
                    (
                        persona_key,
                        float(updated_at),
                        max(0.0, min(1.0, float(energy))),
                        max(0.0, min(1.0, float(mood))),
                    ),
                )
                conn.execute(
                    "DELETE FROM character_history WHERE at < ?",
                    (float(updated_at) - 7 * 86400.0,),
                )
            conn.commit()

    def character_history(
        self,
        persona_key: str,
        *,
        since: float,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        """读取某 persona 在 `since` 之后的状态采样（按时间升序）。"""
        with self._lock:
            rows = self._require().execute(
                "SELECT persona_key, at, energy, mood FROM character_history "
                "WHERE persona_key = ? AND at >= ? ORDER BY at ASC LIMIT ?",
                (persona_key, float(since), int(limit)),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_characters(self, limit: int = 100) -> list[dict[str, Any]]:
        """列出全部 persona 的角色状态（按更新时间倒序）。"""
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM character_state ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            data = self._row_to_dict(row)
            data["reasons"] = loads(row["reasons_json"], [])
            data["extra"] = loads(row["extra_json"], {})
            result.append(data)
        return result

    # ------------------------------------------------------------------ 主动意图（M2）
    def insert_proactive_intent(
        self,
        *,
        intent_id: str,
        session_id: str,
        persona_key: str,
        kind: str,
        content_hint: str,
        due_at: float,
        confidence: float,
        reason: str,
        dedupe_key: str,
        created_at: float | None = None,
        status: str = "pending",
    ) -> bool:
        """插入一条主动意图；`dedupe_key` 冲突时静默忽略，返回是否真的插入。"""
        now = self._now() if created_at is None else float(created_at)
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO proactive_intents(
                  id, session_id, persona_key, kind, content_hint, due_at,
                  confidence, reason, status, dedupe_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    intent_id,
                    session_id,
                    persona_key,
                    kind,
                    content_hint,
                    float(due_at),
                    float(confidence),
                    reason,
                    status,
                    dedupe_key,
                    now,
                    now,
                ),
            )
            conn.commit()
            return bool(cursor.rowcount)

    def update_proactive_status(
        self,
        intent_id: str,
        status: str,
        *,
        sent_at: float | None = None,
    ) -> bool:
        """切换意图状态；`sent_at` 只在需要时更新。"""
        now = self._now()
        with self._lock:
            conn = self._require()
            if sent_at is None:
                cursor = conn.execute(
                    "UPDATE proactive_intents SET status = ?, updated_at = ? "
                    "WHERE id = ?",
                    (status, now, intent_id),
                )
            else:
                cursor = conn.execute(
                    "UPDATE proactive_intents SET status = ?, updated_at = ?, "
                    "sent_at = ? WHERE id = ?",
                    (status, now, float(sent_at), intent_id),
                )
            conn.commit()
        return bool(cursor.rowcount)

    def get_proactive_intent(self, intent_id: str) -> dict[str, Any] | None:
        """按 id 取一条主动意图。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM proactive_intents WHERE id = ?", (intent_id,)
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_proactive_intents(
        self,
        limit: int = 50,
        statuses: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """列出最近的主动意图（可按状态过滤）。"""
        with self._lock:
            conn = self._require()
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                rows = conn.execute(
                    f"SELECT * FROM proactive_intents WHERE status IN ({placeholders}) "
                    "ORDER BY created_at DESC LIMIT ?",
                    (*statuses, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM proactive_intents ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def count_proactive_since(
        self,
        session_id: str,
        since: float,
        statuses: Sequence[str] = ("sent", "acked"),
    ) -> int:
        """统计某会话自 `since` 起成功投递/被接管的意图数（每日上限用）。"""
        if not statuses:
            return 0
        placeholders = ",".join("?" for _ in statuses)
        with self._lock:
            row = self._require().execute(
                f"""
                SELECT COUNT(*) FROM proactive_intents
                WHERE session_id = ? AND created_at >= ? AND status IN ({placeholders})
                """,
                (session_id, float(since), *statuses),
            ).fetchone()
        return int(row[0]) if row else 0

    def has_proactive_intent(
        self, session_id: str, kind: str, since: float
    ) -> bool:
        """某会话自 `since` 起是否已经有过同类意图（每日去重用）。"""
        with self._lock:
            row = self._require().execute(
                """
                SELECT 1 FROM proactive_intents
                WHERE session_id = ? AND kind = ? AND created_at >= ? LIMIT 1
                """,
                (session_id, kind, float(since)),
            ).fetchone()
        return row is not None

    def purge_proactive_intents(self, older_than: float) -> int:
        """清理过老的意图记录，返回删除行数。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "DELETE FROM proactive_intents WHERE created_at < ?",
                (float(older_than),),
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    # ------------------------------------------------------------------ 主动候选源
    def list_relationships(self, limit: int = 200) -> list[dict[str, Any]]:
        """列出全部会话的关系状态（主动行为扫描候选源）。"""
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM relationship_state ORDER BY updated_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            data = self._row_to_dict(row)
            data["pending_promises"] = loads(row["pending_promises"], [])
            result.append(data)
        return result

    def session_last_active(self, session_id: str) -> float:
        """返回会话最后一次更新时间；无记录返回 0。"""
        with self._lock:
            row = self._require().execute(
                "SELECT updated_at FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return float(row["updated_at"] or 0.0) if row else 0.0

    def latest_topic_title(self, session_id: str) -> str:
        """返回会话最近活跃话题的标题（主动消息的引用素材）。"""
        with self._lock:
            row = self._require().execute(
                "SELECT title FROM topics WHERE session_id = ? "
                "ORDER BY last_active_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return str(row["title"] or "") if row else ""

    # ------------------------------------------------------------------ logs
    def insert_turn_log(
        self,
        *,
        turn_id: str,
        session_id: str,
        decision_json: str,
        injected_tokens: int,
        dropped_json: str | None = None,
    ) -> None:
        """写一轮决策日志。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO turn_logs(
                  turn_id, session_id, decision_json, injected_tokens,
                  dropped_items, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    session_id,
                    decision_json,
                    int(injected_tokens),
                    dropped_json,
                    self._now(),
                ),
            )
            conn.commit()

    def get_turn_log(self, turn_id: str) -> dict[str, Any] | None:
        """按 turn_id 取日志。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM turn_logs WHERE turn_id = ? ORDER BY id DESC LIMIT 1",
                (turn_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_turn_logs(
        self, session_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """列出会话最近的决策日志。"""
        with self._lock:
            rows = self._require().execute(
                """
                SELECT * FROM turn_logs WHERE session_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def insert_archive_failure(
        self,
        *,
        turn_id: str | None,
        stage: str,
        error: str,
        payload: str | None = None,
    ) -> None:
        """记录归档最终失败（payload 截断到 8KB）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO archive_failures(
                  turn_id, stage, error, payload, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    stage,
                    error[:2000],
                    (payload or "")[:8192],
                    self._now(),
                ),
            )
            conn.commit()

    def purge_turn_logs(self, older_than: float) -> int:
        """清理过期决策日志，返回删除行数。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "DELETE FROM turn_logs WHERE created_at < ?", (float(older_than),)
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    def purge_sessions(self, prefix: str) -> dict[str, int]:
        """按 `session_id` 前缀删除会话及其全部数据（清理测试会话用，问题 8）。

        Args:
            prefix: 会话 ID 前缀（如 `webchat:FriendMessage:webchat!astrbot`）。

        Returns:
            每张表删除的行数。
        """
        like = f"{prefix}%"
        counts: dict[str, int] = {}
        # 先删子表再删父表（foreign_keys=ON），topic_stack 依赖 topics。
        with self._lock:
            conn = self._require()
            for table in (
                "topic_stack",
                "topics",
                "turn_logs",
                "memories",
                "relationship_state",
                "session_state",
                "sessions",
            ):
                cursor = conn.execute(
                    f"DELETE FROM {table} WHERE session_id LIKE ?", (like,)
                )
                counts[table] = int(cursor.rowcount or 0)
            conn.commit()
        return counts

    # ------------------------------------------------------------------ 页面统计
    def recent_turn_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """全局最近的决策日志（页面用）。"""
        with self._lock:
            rows = self._require().execute(
                """
                SELECT id, turn_id, session_id, decision_json, injected_tokens,
                       dropped_items, created_at
                FROM turn_logs ORDER BY created_at DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def recent_topics(self, limit: int = 50) -> list[dict[str, Any]]:
        """全局最近活跃的话题（页面用）。"""
        with self._lock:
            rows = self._require().execute(
                """
                SELECT id, session_id, title, summary, status, created_at, last_active_at
                FROM topics ORDER BY last_active_at DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_all_topics(self, limit: int = 1000) -> list[dict[str, Any]]:
        """列出全部话题（标题净化迁移用）。"""
        with self._lock:
            rows = self._require().execute(
                "SELECT id, session_id, title, summary, status, last_active_at "
                "FROM topics ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def list_topics_needing_title_backfill(
        self, limit: int = 500
    ) -> list[dict[str, Any]]:
        """列出标题疑似「消息截断」且有摘要可回填的话题（历史脏标题迁移用）。"""
        with self._lock:
            rows = self._require().execute(
                """
                SELECT id, title, summary FROM topics
                WHERE COALESCE(summary, '') != ''
                  AND (
                    title LIKE '%…' OR title LIKE '%...'
                    OR title IS NULL OR title = ''
                  )
                ORDER BY id LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def stats(self) -> dict[str, int]:
        """表计数（页面概览用）。"""
        with self._lock:
            conn = self._require()

            def count(table: str) -> int:
                row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                return int(row[0]) if row else 0

            return {
                "sessions": count("sessions"),
                "topics": count("topics"),
                "memories": count("memories"),
                "turn_logs": count("turn_logs"),
                "archive_failures": count("archive_failures"),
            }

    # ------------------------------------------------------------------ export
    def export_session(self, session_id: str) -> dict[str, Any]:
        """导出单个会话的全部数据。"""
        with self._lock:
            conn = self._require()
            topics = [
                self._row_to_dict(row)
                for row in conn.execute(
                    "SELECT * FROM topics WHERE session_id = ? ORDER BY id", (session_id,)
                ).fetchall()
            ]
            memories = []
            for row in conn.execute(
                "SELECT * FROM memories WHERE session_id = ? ORDER BY id", (session_id,)
            ).fetchall():
                data = self._row_to_dict(row)
                data["keywords"] = self._decode_keywords(row["keywords"])
                memories.append(data)
            logs = [
                self._row_to_dict(row)
                for row in conn.execute(
                    "SELECT * FROM turn_logs WHERE session_id = ? ORDER BY id",
                    (session_id,),
                ).fetchall()
            ]
        return {
            "session_id": session_id,
            "session_state": self.load_session_state(session_id),
            "topics": topics,
            "memories": memories,
            "relationship": self.load_relationship(session_id),
            "turn_logs": logs,
            "exported_at": self._now(),
        }

    # ------------------------------------------------------------------ plugin meta
    def get_meta(self, key: str, default: Any = None) -> Any:
        """读取插件级元数据（跨重载持久化的小状态）。"""
        with self._lock:
            row = self._require().execute(
                "SELECT value FROM plugin_meta WHERE key = ?", (key,)
            ).fetchone()
        return loads(row["value"], default) if row else default

    def set_meta(self, key: str, value: Any) -> None:
        """写入插件级元数据（UPSERT）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO plugin_meta(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, dumps(value), self._now()),
            )
            conn.commit()

    def session_revision(self, session_id: str) -> int:
        """会话修订号：回滚/清空/新建后递增，旧归档任务据此失效。"""
        try:
            return int(self.get_meta(f"session_revision:{session_id}", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def bump_session_revision(self, session_id: str) -> int:
        """递增并返回会话修订号（单调、持久化）。"""
        sid = str(session_id or "")
        if not sid:
            return 0
        value = self.session_revision(sid) + 1
        self.set_meta(f"session_revision:{sid}", value)
        return value

    def bump_session_revisions_prefix(self, prefix: str) -> int:
        """递增某前缀下所有已有会话的修订号；返回受影响会话数。"""
        pre = str(prefix or "")
        if not pre:
            return 0
        rows = self._require().execute(
            "SELECT key FROM plugin_meta WHERE key LIKE 'session_revision:%'"
        ).fetchall()
        count = 0
        for row in rows:
            sid = str(row["key"])[len("session_revision:") :]
            if sid.startswith(pre):
                self.bump_session_revision(sid)
                count += 1
        return count

    def take_meta(self, key: str) -> Any:
        """原子地取出并删除一条元数据（一次性覆盖的并发安全实现）。

        读取与删除在同一个 `_lock` 临界区里完成，多个并发请求只有一个能拿到值
        （M4「一次性判定纠正」的并发点击只生效一次）。
        """
        with self._lock:
            conn = self._require()
            row = conn.execute(
                "SELECT value FROM plugin_meta WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM plugin_meta WHERE key = ?", (key,))
            conn.commit()
        return loads(row["value"], None)

    # ------------------------------------------------------------------ 本地账户（登录页）
    def create_local_account(
        self, *, username: str, password_hash: str, now: float
    ) -> bool:
        """创建唯一账户；已存在时返回 False（并发注册只有一方成功）。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO local_accounts(
                  id, username, password_hash, created_at, updated_at
                ) VALUES (1, ?, ?, ?, ?)
                """,
                (username, password_hash, float(now), float(now)),
            )
            conn.commit()
            return bool(cursor.rowcount)

    def get_local_account(self) -> dict[str, Any] | None:
        """读取唯一账户；未注册返回 None。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM local_accounts WHERE id = 1"
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def update_local_account_password(self, password_hash: str, now: float) -> bool:
        """重置密码（管理员命令/将来找回用）。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "UPDATE local_accounts SET password_hash = ?, updated_at = ? WHERE id = 1",
                (password_hash, float(now)),
            )
            conn.commit()
            return bool(cursor.rowcount)

    def delete_local_account(self) -> bool:
        """删除账户及其全部会话（管理员重置用）。"""
        with self._lock:
            conn = self._require()
            conn.execute("DELETE FROM auth_sessions")
            cursor = conn.execute("DELETE FROM local_accounts WHERE id = 1")
            conn.commit()
            return bool(cursor.rowcount)

    def create_auth_session(
        self,
        *,
        token_hash: str,
        username: str,
        now: float,
        expires_at: float,
    ) -> None:
        """写入一条会话（token 只存哈希）。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT INTO auth_sessions(token_hash, username, created_at, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (token_hash, username, float(now), float(expires_at)),
            )
            conn.commit()

    def get_auth_session(self, token_hash: str) -> dict[str, Any] | None:
        """按 token 哈希取会话。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM auth_sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def delete_auth_session(self, token_hash: str) -> bool:
        """删除一条会话（登出/过期清理）。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,)
            )
            conn.commit()
            return bool(cursor.rowcount)

    def delete_expired_auth_sessions(self, now: float) -> int:
        """清理过期会话，返回删除行数。"""
        with self._lock:
            conn = self._require()
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE expires_at <= ?", (float(now),)
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    # ------------------------------------------------------------------ internals
    def insert_persona_change(
        self,
        *,
        change_id: str,
        persona_key: str,
        timestamp: float,
        layer: str,
        field: str,
        old_value: Any,
        new_value: Any,
        evidence_ids: Sequence[str] = (),
        source_diversity: Any = None,
        turn_source: str = "",
        reason: str = "",
    ) -> None:
        """追加一条人格 L/M/S 变更日志。"""
        with self._lock:
            conn = self._require()
            conn.execute(
                """
                INSERT OR IGNORE INTO persona_changes(
                  change_id, persona_key, timestamp, layer, field,
                  old_value, new_value, evidence_ids, source_diversity,
                  turn_source, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(change_id),
                    str(persona_key),
                    float(timestamp),
                    str(layer),
                    str(field),
                    json.dumps(old_value, ensure_ascii=False),
                    json.dumps(new_value, ensure_ascii=False),
                    json.dumps(list(evidence_ids), ensure_ascii=False),
                    json.dumps(source_diversity, ensure_ascii=False),
                    str(turn_source),
                    str(reason),
                ),
            )
            conn.commit()

    def list_persona_changes(
        self,
        persona_key: str = "",
        *,
        layer: str = "",
        since: float = 0.0,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """列出人格变更（新到旧）；limit 夹到 1..500。"""
        clauses: list[str] = []
        params: list[Any] = []
        if persona_key:
            clauses.append("persona_key = ?")
            params.append(str(persona_key))
        if layer:
            clauses.append("layer = ?")
            params.append(str(layer))
        if since:
            clauses.append("timestamp >= ?")
            params.append(float(since))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT * FROM persona_changes " + where
            + " ORDER BY timestamp DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._require().execute(sql, tuple(params)).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def get_persona_change(self, change_id: str) -> dict[str, Any] | None:
        """按 change_id 取一条人格变更。"""
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM persona_changes WHERE change_id = ?",
                (str(change_id),),
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        """把 Row 转成 dict。"""
        return dict(row)

    def _decode_keywords(self, raw: str | None) -> list[str]:
        """解析 keywords 列。"""
        value = loads(raw, [])
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    def _now(self) -> float:
        """统一时间来源。"""
        return time.time()

    def _require(self) -> sqlite3.Connection:
        """返回连接；若启动时没能连上（例如库被上一个实例短暂占用），这里再试一次。

        自愈很重要：`initialize()` 失败后插件不会重启，之前只能等用户重载；
        现在下一条消息走到这里就能把库补上（RLock 允许在持锁块内再取锁）。
        """
        if self._conn is None:
            try:
                self.init()
            except sqlite3.Error:
                raise
        if self._conn is None:
            raise sqlite3.Error("store is not initialized")
        return self._conn
