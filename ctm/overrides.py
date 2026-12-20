"""一次性判定纠正（M4）：`POST /judge/override` 的存储与状态机。

规则（见 docs/ROADMAP.md §8）：

* 只覆盖**下一轮**判定：写 `plugin_meta`，`take()` 原子取出并删除，用掉即删；
* 10 分钟 TTL：过期即失效并记审计；
* 并发点击只生效一次（`Store.take_meta` 在同一把锁里读取+删除）；
* 每次设置/使用/过期都写一条审计（最多保留 20 条），供页面与日志追溯。
* 不做人格锁定；`auto` 模式下覆盖动作仍然生效，但不会跳过冷却检查。
"""

from __future__ import annotations

import time
from typing import Any, Callable

OVERRIDE_TTL_SECONDS = 600
AUDIT_KEY = "judge_override:audit"
AUDIT_LIMIT = 20
#: 允许覆盖的动作（与 ctm.enums.TopicAction 的 value 一致）。
VALID_ACTIONS = ("continue", "soft_boundary", "hard_switch")


def _key(session_id: str) -> str:
    """每个会话一把覆盖键。"""
    return f"judge_override:{session_id}"


class JudgeOverride:
    """一次性判定覆盖的读写门面。"""

    def __init__(
        self, store: Any, *, clock: Callable[[], float] = time.time
    ) -> None:
        """初始化。

        Args:
            store: `ctm.store.Store`（提供 get_meta / set_meta / take_meta）。
            clock: 时钟；测试注入假时钟。
        """
        self._store = store
        self._clock = clock

    def set(
        self,
        session_id: str,
        action: str,
        *,
        actor: str = "page",
        now: float | None = None,
    ) -> dict[str, Any]:
        """登记一次覆盖；返回落库条目。非法动作抛 `ValueError`。"""
        action = str(action or "").strip().lower()
        if action not in VALID_ACTIONS:
            raise ValueError(f"action must be one of {VALID_ACTIONS}")
        session_id = str(session_id or "").strip()
        if not session_id:
            raise ValueError("session_id required")
        moment = float(self._clock() if now is None else now)
        entry = {
            "session_id": session_id,
            "action": action,
            "actor": actor,
            "created_at": moment,
            "expires_at": moment + OVERRIDE_TTL_SECONDS,
        }
        self._store.set_meta(_key(session_id), entry)
        self._audit(
            {
                "at": moment,
                "event": "set",
                "session_id": session_id,
                "action": action,
                "actor": actor,
            }
        )
        return entry

    def peek(
        self, session_id: str, *, now: float | None = None
    ) -> dict[str, Any] | None:
        """查看当前覆盖（不消费）；过期条目会被清理。"""
        entry = self._store.get_meta(_key(session_id))
        if not isinstance(entry, dict):
            return None
        moment = float(self._clock() if now is None else now)
        if moment > float(entry.get("expires_at") or 0.0):
            self._clear(session_id)
            self._audit(
                {
                    "at": moment,
                    "event": "expired",
                    "session_id": session_id,
                    "action": str(entry.get("action") or ""),
                    "actor": str(entry.get("actor") or ""),
                }
            )
            return None
        return entry

    def take(
        self, session_id: str, *, now: float | None = None
    ) -> str | None:
        """原子取出并消费覆盖；返回 action 或 None。"""
        entry = self._store.take_meta(_key(session_id))
        if not isinstance(entry, dict):
            return None
        moment = float(self._clock() if now is None else now)
        if moment > float(entry.get("expires_at") or 0.0):
            self._audit(
                {
                    "at": moment,
                    "event": "expired",
                    "session_id": session_id,
                    "action": str(entry.get("action") or ""),
                    "actor": str(entry.get("actor") or ""),
                }
            )
            return None
        action = str(entry.get("action") or "")
        if action not in VALID_ACTIONS:
            return None
        self._audit(
            {
                "at": moment,
                "event": "used",
                "session_id": session_id,
                "action": action,
                "actor": str(entry.get("actor") or ""),
            }
        )
        return action

    def audit(self, limit: int = AUDIT_LIMIT) -> list[dict[str, Any]]:
        """返回最近的覆盖审计（新的在前）。"""
        rows = self._store.get_meta(AUDIT_KEY, [])
        if not isinstance(rows, list):
            return []
        return [row for row in rows[: max(1, limit)] if isinstance(row, dict)]

    # ------------------------------------------------------------------ internal
    def _clear(self, session_id: str) -> None:
        try:
            # plugin_meta 没有删除单个键的公开方法，用 take_meta 消费掉。
            self._store.take_meta(_key(session_id))
        except Exception:  # noqa: BLE001 - 清理失败不影响主链路
            pass

    def _audit(self, entry: dict[str, Any]) -> None:
        try:
            rows = self._store.get_meta(AUDIT_KEY, [])
            if not isinstance(rows, list):
                rows = []
            rows.insert(0, entry)
            self._store.set_meta(AUDIT_KEY, rows[:AUDIT_LIMIT])
        except Exception:  # noqa: BLE001 - 审计失败不影响主链路
            pass
