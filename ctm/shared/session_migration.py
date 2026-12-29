"""把共享会话组成员的旧短期/长期记忆迁移到 shared:<alias> 目标。

幂等：重复 startup 不会重复写入（短期按 type+content+turn 去重；
长期按目标 scope 的 dedupe_hash 去重）。旧行保留不删，避免用户丢失独立数据。
"""

from __future__ import annotations

from typing import Any


def migrate_shared_sessions(
    store: Any,
    lt: Any,
    groups: dict[str, list[str]] | None,
) -> dict[str, int]:
    stats = {"short": 0, "long": 0}
    if not isinstance(groups, dict):
        return stats
    for alias, sessions in groups.items():
        if not alias or not isinstance(sessions, (list, tuple)):
            continue
        target = f"shared:{alias}"
        for src in sessions:
            src = str(src or "").strip()
            if not src or src == target:
                continue
            try:
                stats["short"] += int(store.migrate_memory_session(src, target) or 0)
            except Exception:  # noqa: BLE001
                pass
            if lt is None:
                continue
            parts = src.split(":")
            platform = parts[0] if parts else ""
            target_id = parts[-1] if len(parts) > 1 else ""
            if not platform or not target_id:
                continue
            if "Group" in src:
                scopes = [("group", f"{platform}:{target_id}")]
            else:
                scopes = [("user", f"{platform}:{target_id}")]
            for source_scope_type, source_scope_id in scopes:
                try:
                    stats["long"] += int(
                        lt.migrate_scope(
                            source_scope_type,
                            source_scope_id,
                            "user",
                            target,
                            platform_id="shared",
                            source_session=target,
                        )
                        or 0
                    )
                except Exception:  # noqa: BLE001
                    pass
    return stats
