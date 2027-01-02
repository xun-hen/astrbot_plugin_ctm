"""core 调 memory 的唯一入口：构造请求、写预算、透传诊断与撤销。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..enums import MemoryType
from ..memory import recall as memory_recall
from ..memory import revoke as memory_revoke
from ..memory import write as memory_write
from ..memory.logs import diag_for, merge_diag
from ..memory_store import RecallItem
from ..shared.types import (
    RecallRequest,
    RecallResponse,
    RevokeRequest,
    RevokeResult,
    WriteEvent,
    WriteResult,
)

MEMORY_DIAG_EXTRA = "ctm_memory_diag"
_ROLEPLAY_RE = re.compile(
    r"角色扮演|扮演|来演|你演|假装你是|假设你是|当我的.*(?:女友|男友|老婆|老公|妹妹|姐姐)",
    re.I,
)


@dataclass
class ShortRecallOutcome:
    items: list[RecallItem]
    response: RecallResponse

    def diag(self) -> dict[str, Any]:
        return diag_for(self.response)


@dataclass
class LongRecallOutcome:
    text: str
    tokens: int
    response: RecallResponse

    def diag(self) -> dict[str, Any]:
        return diag_for(self.response)


class MemoryCaller:
    """记忆模块和插件运行态之间唯一接线点（不把 core 对象传进 memory）。"""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin

    def _short_backend(self) -> Any:
        return getattr(self._plugin, "memory", None)

    def _long_backend(self) -> Any:
        return getattr(self._plugin, "lt", None)

    def _groups(self) -> dict[str, list[str]]:
        cfg = getattr(getattr(self._plugin, "cfg", None), "memory", None)
        groups = getattr(cfg, "shared_sessions", None)
        return groups if isinstance(groups, dict) else {}

    def _identity_for_event(self, event: Any) -> tuple[str, str, str, bool, str]:
        from ..shared.session_groups import memory_identity

        group_id = str(getattr(event, "get_group_id", lambda: "")() or "")
        return memory_identity(
            str(getattr(event, "unified_msg_origin", "") or ""),
            str(getattr(event, "get_platform_id", lambda: "")() or ""),
            str(getattr(event, "get_sender_id", lambda: "")() or ""),
            group_id,
            bool(group_id),
            self._groups(),
        )

    def _identity_for_session(self, session_id: str) -> tuple[str, str, str, bool, str]:
        from ..shared.session_groups import memory_identity

        raw = str(session_id or "")
        parts = raw.split(":")
        platform = parts[0] if parts else ""
        target = parts[-1] if len(parts) > 1 else ""
        is_group = "Group" in raw
        return memory_identity(
            raw,
            platform,
            "" if is_group else target,
            target if is_group else "",
            is_group,
            self._groups(),
        )

    async def recall_short(self, signal: Any, state: Any) -> ShortRecallOutcome:
        cfg = getattr(getattr(self._plugin, "cfg", None), "memory", None)
        budget = int(getattr(cfg, "injection_budget_tokens", 0) or 0)
        request = RecallRequest(
            channel="short",
            session_id=str(getattr(signal, "session_id", "") or ""),
            query=str(getattr(signal, "text", "") or ""),
            topic_text=str(getattr(state, "current_topic", "") or ""),
            emotion_score=float(getattr(signal, "emotion_score", 0.0) or 0.0),
            max_tokens=budget,
        )
        response = await memory_recall(
            request, short_backend=self._short_backend()
        )
        items: list[RecallItem] = []
        for candidate in response.candidates:
            meta = candidate.metadata or {}
            try:
                memory_type = MemoryType(str(meta.get("memory_type") or candidate.kind))
            except ValueError:
                continue
            try:
                memory_id = int(meta.get("memory_id") or candidate.id)
            except (TypeError, ValueError):
                continue
            items.append(
                RecallItem(
                    memory_id=memory_id,
                    memory_type=memory_type,
                    content=candidate.content,
                    score=candidate.score,
                    relevance=float(meta.get("relevance") or 0.0),
                    salience=float(meta.get("salience") or 0.0),
                    recency=float(meta.get("recency") or 0.0),
                    usage=float(meta.get("usage") or 0.0),
                    reason=str(meta.get("reason") or ""),
                )
            )
        return ShortRecallOutcome(items=items, response=response)

    async def recall_long(
        self,
        event: Any,
        req: Any,
        *,
        max_tokens: int | None = None,
    ) -> LongRecallOutcome:
        query = str(
            getattr(req, "prompt", "") or getattr(event, "message_str", "") or ""
        ).strip()
        # 查询扩展：只补当前话题标题（有限、同一话题），不翻长期历史，避免跨话题误召回。
        try:
            topic_state = getattr(self._plugin, "topic_sm", None)
            if topic_state is not None and query:
                state = topic_state.load(str(getattr(event, "unified_msg_origin", "") or ""))
                topic = str(getattr(state, "current_topic", "") or "").strip()
                if topic and topic not in query:
                    query = f"{query} {topic}"[:500]
        except Exception:  # noqa: BLE001
            pass
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_event(event)
        )
        lt_cfg = getattr(
            getattr(self._plugin, "cfg", None), "longterm", None
        )
        allow_agentic = bool(getattr(lt_cfg, "allow_agentic", False))
        agentic_budget = int(
            getattr(lt_cfg, "agentic_budget_tokens", 400) or 400
        )
        if max_tokens is not None:
            agentic_budget = min(agentic_budget, max(1, int(max_tokens)))
        request = RecallRequest(
            channel="long",
            session_id=mem_session,
            platform_id=platform_id,
            sender_id=sender_id,
            group_id=group_id,
            is_group=is_group,
            query=query,
            max_tokens=max_tokens,
            allow_agentic=allow_agentic,
            agentic_budget=agentic_budget,
            agentic_max_rounds=int(
                getattr(lt_cfg, "agentic_max_rounds", 2) or 2
            ),
        )
        response = await memory_recall(
            request,
            long_backend=self._long_backend(),
        )
        text = response.text or ""
        tokens = int(response.consumed_tokens or 0) if text else 0
        return LongRecallOutcome(text=text, tokens=tokens, response=response)

    def record_diag(
        self, event: Any, channel: str, response: RecallResponse
    ) -> dict[str, Any]:
        try:
            existing = event.get_extra(MEMORY_DIAG_EXTRA)
        except Exception:  # noqa: BLE001
            existing = None
        merged = merge_diag(existing, channel, response)
        try:
            event.set_extra(MEMORY_DIAG_EXTRA, merged)
        except Exception:  # noqa: BLE001
            pass
        return merged

    def _flags(self, event: Any, user_text: str) -> tuple[bool, bool]:
        try:
            decision = event.get_extra("ctm_decision")
        except Exception:  # noqa: BLE001
            decision = None
        intent = getattr(decision, "intent", None) if decision is not None else None
        acts: list[str] = []
        if isinstance(intent, dict):
            acts = [str(a) for a in intent.get("dialogue_acts") or []]
        is_irony = "irony" in acts
        is_roleplay = bool(_ROLEPLAY_RE.search(user_text or ""))
        return is_roleplay, is_irony

    def write_longterm(
        self, event: Any, response_text: str, *, decision: Any = None
    ) -> WriteResult:
        user_text = str(getattr(event, "message_str", "") or "")
        is_roleplay, is_irony = self._flags(event, user_text)
        if decision is not None:
            intent = getattr(decision, "intent", None)
            if isinstance(intent, dict):
                acts = [str(a) for a in intent.get("dialogue_acts") or []]
                if "irony" in acts:
                    is_irony = True
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_event(event)
        )
        # scope 走共享映射，但 source_session 保留真实平台会话（follow_up 主动消息要回到原会话）。
        raw_session = str(getattr(event, "unified_msg_origin", "") or "")
        revision = 0
        try:
            revision = int(
                self._plugin.store.session_revision(raw_session or mem_session) or 0
            )
        except Exception:  # noqa: BLE001
            revision = 0
        write_event = WriteEvent(
            session_id=raw_session or mem_session,
            platform_id=platform_id,
            sender_id=sender_id,
            group_id=group_id,
            is_group=is_group,
            user_text=user_text,
            assistant_text=str(response_text or ""),
            is_roleplay=is_roleplay,
            is_irony=is_irony,
            revision=revision,
            source_turn_id=str(getattr(decision, "turn_id", "") or ""),
        )
        return memory_write(write_event, long_backend=self._long_backend())

    def revoke_longterm(
        self, event: Any, memory_id: str = "", *, query: str = ""
    ) -> RevokeResult:
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_event(event)
        )
        request = RevokeRequest(
            session_id=mem_session,
            platform_id=platform_id,
            sender_id=sender_id,
            group_id=group_id,
            is_group=is_group,
            memory_id=str(memory_id or ""),
            query=str(query or ""),
        )
        return memory_revoke(request, long_backend=self._long_backend())

    def search_longterm(
        self,
        event: Any,
        query: str,
        *,
        scope: str = "auto",
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        backend = self._long_backend()
        if backend is None:
            return []
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_event(event)
        )
        try:
            return list(
                backend.search(
                    session_id=mem_session,
                    platform_id=platform_id,
                    sender_id=sender_id,
                    group_id=group_id,
                    is_group=is_group,
                    query=str(query or ""),
                    scope=scope,
                    limit=limit,
                )
                or []
            )
        except Exception:  # noqa: BLE001
            return []

    def search_longterm_session(
        self, session_id: str, query: str, *, limit: int = 8
    ) -> list[dict[str, Any]]:
        """按 session 推导作用域检索长期记忆（给不具备 event 的 core 子模块用）。"""
        backend = self._long_backend()
        if backend is None:
            return []
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_session(str(session_id or ""))
        )
        try:
            return list(
                backend.search(
                    session_id=mem_session,
                    platform_id=platform_id,
                    sender_id=sender_id,
                    group_id=group_id,
                    is_group=is_group,
                    query=str(query or ""),
                    scope="auto",
                    limit=max(1, min(int(limit or 8), 20)),
                )
                or []
            )
        except Exception:  # noqa: BLE001
            return []

    def save_longterm(
        self,
        event: Any,
        content: str,
        *,
        kind: str = "fact",
        slot_key: str = "",
    ) -> dict[str, Any] | None:
        backend = self._long_backend()
        if backend is None:
            return None
        platform_id, sender_id, group_id, is_group, mem_session = (
            self._identity_for_event(event)
        )
        try:
            return backend.save(
                session_id=mem_session,
                platform_id=platform_id,
                sender_id=sender_id,
                group_id=group_id,
                is_group=is_group,
                content=content,
                kind=kind,
                slot_key=slot_key,
            )
        except Exception:  # noqa: BLE001
            return None
