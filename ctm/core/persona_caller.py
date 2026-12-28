"""core 调 persona 的唯一入口：装载状态、渲染、观察、回滚与原生人格只读信息。"""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any

from .. import persona as persona_mod
from ..observability import LogCode, log_event
from ..persona import extract as persona_extract
from ..shared.pragmatics import dialogue_flags
from ..shared.types import PersonaState

PERSONA_DIAG_EXTRA = "ctm_persona_diag"


class PersonaCaller:
    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin
        self._llm_turns: dict[str, int] = {}
        self._llm_tasks: set[asyncio.Task] = set()

    @property
    def cfg(self) -> Any:
        return getattr(getattr(self._plugin, "cfg", None), "persona", None)

    def _store(self) -> Any:
        return getattr(self._plugin, "store", None)

    async def native_info(self, session_id: str) -> dict[str, Any]:
        """只读当前会话 persona id；不读取/不记录原生人格全文。"""
        try:
            getter = getattr(self._plugin, "_current_persona_id", None)
            persona_id = await getter(session_id) if getter is not None else None
        except Exception:  # noqa: BLE001
            persona_id = None
        pid = str(persona_id or "").strip()
        return {
            "native_persona_available": bool(pid),
            "native_persona_id": hashlib.sha1(pid.encode("utf-8")).hexdigest()[:8] if pid else "",
        }

    async def persona_key_for(self, session_id: str) -> str:
        try:
            getter = getattr(self._plugin, "_persona_key_for", None)
            key = await getter(session_id) if getter is not None else None
        except Exception:  # noqa: BLE001
            key = None
        return str(key or getattr(self.cfg, "persona_key_default", "default") or "default")

    def load_state(self, persona_key: str) -> PersonaState:
        from ..persona.store import load_state

        return load_state(self._store(), persona_key, self.cfg, time.time())

    async def observe_turn(
        self,
        session_id: str,
        persona_key: str,
        text: str,
        *,
        turn_id: str = "",
        turn_source: str = "user_turn",
        intent: dict | None = None,
        now: float | None = None,
        relationship: Any = None,
        character: Any = None,
    ) -> dict[str, Any] | None:
        if self.cfg is None or not self.cfg.enabled:
            return None
        is_roleplay, is_irony = dialogue_flags(text, intent)
        state, decisions, diag = persona_mod.observe(
            self._store(),
            persona_key,
            text,
            self.cfg,
            session_id=session_id,
            turn_id=turn_id,
            now=now,
            is_roleplay=is_roleplay,
            is_irony=is_irony,
            turn_source=turn_source,
            relationship=relationship,
            character=character,
        )
        diag["L"] = {k: round(float(v), 4) for k, v in state.L.items()}
        diag["M"] = dict(state.M.get("relation") or {})
        diag["S"] = {k: state.S.get(k) for k in ("energy", "mood") if k in state.S}
        if (
            not is_roleplay
            and not is_irony
            and turn_source != "proactive_followup"
        ):
            self._maybe_schedule_llm(
                session_id,
                persona_key,
                text,
                turn_id=turn_id,
                turn_source=turn_source,
                strong=bool(diag.get("signals")),
                now=now,
            )
        return diag

    def _maybe_schedule_llm(
        self,
        session_id: str,
        persona_key: str,
        text: str,
        *,
        turn_id: str,
        turn_source: str,
        strong: bool,
        now: float | None = None,
    ) -> None:
        cfg = self.cfg
        if cfg is None or not getattr(cfg, "async_llm_enabled", False):
            return
        try:
            count = int(self._llm_turns.get(persona_key, 0)) + 1
            self._llm_turns[persona_key] = count
            interval = max(1, int(getattr(cfg, "async_interval_turns", 10) or 10))
            if not strong and count % interval != 0:
                return
            if len(self._llm_tasks) >= 8:
                return
            task = asyncio.create_task(
                self._run_llm_extract(
                    session_id,
                    persona_key,
                    text,
                    turn_id=turn_id,
                    turn_source=turn_source,
                    now=now,
                )
            )
            self._llm_tasks.add(task)
            task.add_done_callback(self._llm_tasks.discard)
        except Exception:  # noqa: BLE001
            pass

    async def _run_llm_extract(
        self,
        session_id: str,
        persona_key: str,
        text: str,
        *,
        turn_id: str,
        turn_source: str,
        now: float | None = None,
    ) -> None:
        try:
            resolve = getattr(self._plugin, "_resolve_provider", None)
            provider = None
            if callable(resolve):
                provider = await resolve(session_id, "")
            if provider is None:
                return
            moment = float(now or time.time())
            signals = await persona_extract.extract_llm_signals(
                text,
                provider,
                persona_key=persona_key,
                session_id=session_id,
                turn_id=turn_id,
                timestamp=moment,
                turn_source=turn_source,
            )
            if not signals:
                return
            _, decisions, _ = persona_mod.observe_signals(
                self._store(),
                persona_key,
                signals,
                self.cfg,
                session_id=session_id,
                turn_id=turn_id,
                now=time.time(),
                turn_source=turn_source,
            )
            log_event(
                LogCode.PERSONA,
                session_id=session_id,
                llm_signals=len(signals),
                applied=sum(1 for d in decisions if d.applied),
                turn_source=turn_source,
            )
        except Exception:  # noqa: BLE001 - 异步抽取失败不影响主链路
            pass

    def render_dialogue(
        self,
        state: PersonaState,
        *,
        relationship: Any = None,
        character: Any = None,
        native_persona_available: bool = False,
        max_tokens: int | None = None,
    ) -> tuple[str, int]:
        return persona_mod.render(
            state,
            relationship=relationship,
            character=character,
            native_persona_available=native_persona_available,
            seed_prompt=getattr(self.cfg, "seed_prompt", ""),
            max_tokens=int(max_tokens or getattr(self.cfg, "inject_max_tokens", 120)),
        )

    async def render_scene(
        self, session_id: str, intent: Any, *, max_tokens: int | None = None
    ) -> tuple[str, int, dict[str, Any]]:
        key = await self.persona_key_for(session_id)
        info = await self.native_info(session_id)
        state = self.load_state(key)
        text, tokens = persona_mod.render_scene(
            state,
            scene="proactive",
            intent=intent,
            native_persona_available=bool(info["native_persona_available"]),
            max_tokens=int(max_tokens or getattr(self.cfg, "proactive_scene_max_tokens", 60)),
        )
        info = dict(info)
        from ..persona.render import scene_style

        info["style"] = scene_style(state)
        return text, tokens, info

    def revoke(self, persona_key: str, change_id: str) -> bool:
        if self.cfg is None:
            return False
        return persona_mod.revoke(
            self._store(), persona_key, change_id, self.cfg
        )

    def snapshot(self, persona_key: str) -> dict[str, Any]:
        if self.cfg is None:
            return {}
        return persona_mod.snapshot(self._store(), persona_key, self.cfg)
