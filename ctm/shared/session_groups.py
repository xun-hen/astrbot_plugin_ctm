"""会话共享记忆映射：把多个 unified_msg_origin 归到同一个 memory alias。

配置示例（memory.shared_sessions）：
    {"me": ["wechat:FriendMessage:wxid", "qq:FriendMessage:123456"]}

- 未配置的会话保持原 session_id / platform:sender 不变。
- 配置的会话：短期记忆用 `shared:<alias>` 作为 memory session_id；
  长期记忆 scope 用 `user:shared:<alias>`。
"""

from __future__ import annotations

import json
from typing import Any


def normalize_shared_sessions(raw: Any) -> dict[str, list[str]]:
    """容错解析 alias -> session_id 列表；支持 JSON 字符串/dict/list。"""
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw or "{}")
        except (ValueError, TypeError):
            return {}
    groups: dict[str, list[str]] = {}
    if isinstance(data, dict):
        for alias, sessions in data.items():
            name = str(alias or "").strip()
            if isinstance(sessions, str):
                sessions = [sessions]
            if not name or not isinstance(sessions, (list, tuple)):
                continue
            clean = [str(item).strip() for item in sessions if str(item).strip()]
            if clean:
                groups[name] = clean
    elif isinstance(data, list):
        for index, item in enumerate(data):
            if isinstance(item, (list, tuple)):
                alias, sessions = f"group{index + 1}", list(item)
            elif isinstance(item, dict):
                alias = str(item.get("alias") or item.get("name") or f"group{index + 1}")
                sessions = item.get("sessions") or item.get("session_ids") or []
            else:
                continue
            clean = [str(s).strip() for s in sessions] if isinstance(sessions, (list, tuple)) else []
            clean = [s for s in clean if s]
            if clean:
                groups[alias.strip() or f"group{index + 1}"] = clean
    return groups


def alias_for_session(session_id: str, groups: dict[str, list[str]] | None) -> str:
    sid = str(session_id or "").strip()
    if not sid or not isinstance(groups, dict):
        return ""
    for alias, sessions in groups.items():
        if sid in (sessions or []):
            return str(alias)
    return ""


def canonical_session(session_id: str, groups: dict[str, list[str]] | None) -> str:
    alias = alias_for_session(session_id, groups)
    return f"shared:{alias}" if alias else str(session_id or "")


def memory_identity(
    session_id: str,
    platform_id: str,
    sender_id: str,
    group_id: str,
    is_group: bool,
    groups: dict[str, list[str]] | None,
) -> tuple[str, str, str, bool, str]:
    """返回 (platform_id, sender_id, group_id, is_group, memory_session_id)。"""
    sid = str(session_id or "").strip()
    alias = alias_for_session(sid, groups)
    if alias:
        return ("shared", alias, "", False, f"shared:{alias}")
    return (
        str(platform_id or ""),
        str(sender_id or ""),
        str(group_id or ""),
        bool(is_group),
        sid,
    )
