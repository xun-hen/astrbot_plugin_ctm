"""memory.recall 入口：按 channel 分派，统一 degraded/conflict/诊断。"""

from __future__ import annotations

from ...shared.types import ConflictFlag, RecallRequest, RecallResponse
from ..agentic import run_agentic
from . import conflict
from .fusion import fuse_responses
from .longterm import recall_longterm
from .shortterm import recall_shortterm


def _conflict_text(flags: list[ConflictFlag]) -> str:
    if not flags:
        return ""
    lines = ["[记忆冲突标记] 以下召回条目可能互相矛盾，请结合当前对话谨慎使用："]
    for flag in flags[:5]:
        lines.append(f"- {flag.reason}：{flag.detail}")
    return "\n".join(lines)


async def recall(
    request: RecallRequest,
    *,
    short_backend=None,
    long_backend=None,
) -> RecallResponse:
    """统一召回入口。

    Args:
        request: 纯数据请求；人格/关系/预算已经在字段里。
        short_backend: 现有 `MemoryStore`（短期）。
        long_backend: 现有 `LongTermMemory`（长期）。
    """
    channel = str(request.channel or "short").lower()
    try:
        if channel in {"short", "shortterm"}:
            response = recall_shortterm(request, short_backend)
        elif channel in {"long", "longterm"}:
            if request.allow_agentic:
                response = await run_agentic(request, long_backend)
            else:
                response = await recall_longterm(request, long_backend)
        elif channel == "agentic":
            response = await run_agentic(request, long_backend)
        elif channel == "all":
            short = recall_shortterm(request, short_backend)
            long = await recall_longterm(request, long_backend)
            response = fuse_responses([short, long])
        else:
            response = RecallResponse(
                channel=channel,
                degraded=True,
                degraded_reason=f"unknown_channel:{channel}",
                degraded_strategy="empty",
            )
    except Exception as exc:  # noqa: BLE001 - 任何召回失败都显式降级
        return RecallResponse(
            channel=channel,
            degraded=True,
            degraded_reason=f"recall:{exc}"[:240],
            degraded_strategy="empty",
        )
    if response.candidates:
        response.candidates, flags = conflict.detect_conflicts(
            response.candidates
        )
        if flags:
            response.conflict_flags = flags
            response.diagnostics["conflict_flags"] = [
                {
                    "kind": flag.kind,
                    "reason": flag.reason,
                    "candidate_ids": flag.candidate_ids,
                }
                for flag in flags
            ]
            note = _conflict_text(flags)
            if response.text:
                response.text = f"{response.text}\n{note}"
                response.consumed_tokens = max(1, len(response.text) // 4)
        else:
            response.diagnostics.setdefault("conflict_flags", [])
    return response
