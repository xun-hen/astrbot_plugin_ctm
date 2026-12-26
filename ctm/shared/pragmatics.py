"""共享语用判断：memory.write 与 persona.extract 使用同一套角色扮演/反讽标记。"""

from __future__ import annotations

import re

ROLEPLAY_RE = re.compile(
    r"角色扮演|扮演|来演|你演|假装你是|假设你是|当我的.*(?:女友|男友|老婆|老公|妹妹|姐姐)",
    re.I,
)


def is_roleplay_text(user_text: str) -> bool:
    return bool(ROLEPLAY_RE.search(str(user_text or "")))


def dialogue_flags(user_text: str, intent: dict | None) -> tuple[bool, bool]:
    """返回 (is_roleplay, is_irony)。"""
    acts: list[str] = []
    if isinstance(intent, dict):
        acts = [str(a) for a in (intent.get("dialogue_acts") or [])]
    return is_roleplay_text(user_text), "irony" in acts
