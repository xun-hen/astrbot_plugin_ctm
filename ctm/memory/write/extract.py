"""长期记忆写入适配：core 只决定触发点，写入/过滤在这里。"""

from __future__ import annotations

from typing import Any

from ...shared.types import WriteEvent, WriteResult


def enqueue_extraction(event: WriteEvent, backend: Any) -> WriteResult:
    """把一轮对话交给长期记忆抽取队列。

    角色扮演/反讽轮次不进入抽取：这两类内容最容易被模型当真，写成高置信记忆。
    """
    if backend is None:
        return WriteResult(skipped=True, reason="long_backend_unavailable")
    if event.is_roleplay:
        return WriteResult(
            skipped=True,
            reason="roleplay",
            diagnostics={"blocked": "is_roleplay"},
        )
    if event.is_irony:
        return WriteResult(
            skipped=True,
            reason="irony",
            diagnostics={"blocked": "is_irony"},
        )
    try:
        backend.observe_turn(
            session_id=event.session_id,
            platform_id=event.platform_id,
            sender_id=event.sender_id,
            group_id=event.group_id,
            is_group=event.is_group,
            user_text=event.user_text,
            assistant_text=event.assistant_text,
            revision=event.revision,
            turn_id=event.source_turn_id,
        )
    except Exception as exc:  # noqa: BLE001
        return WriteResult(
            skipped=True,
            reason=f"enqueue_failed:{exc}"[:240],
        )
    return WriteResult(queued=True, diagnostics={"path": "longterm_extractor"})
