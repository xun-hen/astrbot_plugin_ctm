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

    async def get_sleep_plan(
        self,
        persona_key: str,
        session_id: str = "",
        *,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """今晚就寝时间：20:00 后按人格/日期由模型决定一次，失败回退规则/基础作息。"""
        cfg = self.cfg
        if cfg is None or not getattr(cfg, "enabled", False):
            return None
        if not getattr(cfg, "sleep_decision_enabled", True):
            return None
        from ..persona import sleep as sleep_mod

        plugin_cfg = getattr(self._plugin, "cfg", None)
        char_cfg = getattr(plugin_cfg, "character", None)
        tz_name = getattr(char_cfg, "timezone", "Asia/Shanghai") or "Asia/Shanghai"
        base = getattr(char_cfg, "sleep_start", "23:30") or "23:30"
        clock = float(time.time() if now is None else now)
        nd = sleep_mod.night_date(clock, tz_name)
        store = self._store()
        meta_key = f"sleep_plan:{persona_key}"
        stored = None
        try:
            stored = store.get_meta(meta_key, None)
        except Exception:  # noqa: BLE001
            stored = None
        if (
            isinstance(stored, dict)
            and stored.get("night_date") == nd
            and not force
        ):
            return stored
        dt = sleep_mod.local_now(clock, tz_name)
        plan_minute = sleep_mod._minutes(str(getattr(cfg, "sleep_plan_hour", "20:00")))
        if plan_minute is None:
            plan_minute = 20 * 60
        current = dt.hour * 60 + dt.minute
        if not force and dt.hour >= 6 and current < plan_minute:
            return None

        earliest = str(getattr(cfg, "sleep_bedtime_min", "21:00") or "21:00")
        latest = str(getattr(cfg, "sleep_bedtime_max", "03:00") or "03:00")
        plan: dict[str, Any] = {
            "night_date": nd,
            "bedtime": base,
            "reason": "按基础作息",
            "source": "rule",
            "confidence": 0.0,
            "exception": False,
            "decided_at": clock,
            "persona_key": persona_key,
        }
        memories: list[str] = []
        memory_caller = getattr(self._plugin, "memory_caller", None)
        if memory_caller is not None and session_id:
            try:
                rows = memory_caller.search_longterm_session(
                    session_id,
                    "睡眠 作息 熬夜 跨年 除夕 春节 旅行 生日 考试 约定 今晚 明天",
                    limit=8,
                )
                memories = [
                    f"[{row.get('kind', '')}] {str(row.get('content') or '')[:120]}"
                    for row in rows
                    if isinstance(row, dict) and row.get("content")
                ]
            except Exception:  # noqa: BLE001
                memories = []
        if memories:
            plan["memories"] = memories[:8]
        if getattr(cfg, "sleep_model_enabled", True):
            provider = None
            resolve = getattr(self._plugin, "_resolve_provider", None)
            if callable(resolve):
                try:
                    provider = await resolve(session_id, "")
                except Exception:  # noqa: BLE001
                    provider = None
            info = await self.native_info(session_id) if session_id else {}
            state = self.load_state(persona_key)
            result = await sleep_mod.decide_with_model(
                provider,
                now=clock,
                tz_name=tz_name,
                base_bedtime=base,
                earliest=earliest,
                latest=latest,
                persona_key=persona_key,
                state=state,
                native_persona_id=str(info.get("native_persona_id") or ""),
                memories=memories,
                allow_exception=bool(
                    getattr(cfg, "sleep_exception_enabled", True)
                ),
            )
            if isinstance(result, dict):
                plan.update(
                    bedtime=result["bedtime"],
                    reason=result.get("reason") or "模型决定",
                    confidence=float(result.get("confidence") or 0.0),
                    source="model",
                    exception=bool(result.get("exception")),
                )
        if plan["source"] != "model" or not sleep_mod.valid_bedtime(plan["bedtime"]):
            rule_time, rule_reason = sleep_mod.rule_bedtime(clock, tz_name, base)
            if not sleep_mod.in_bedtime_range(rule_time, earliest, latest):
                rule_time, rule_reason = base, "按基础作息"
            plan.update(
                bedtime=rule_time,
                reason=rule_reason,
                confidence=0.0,
                source="rule",
            )
        try:
            store.set_meta(meta_key, plan)
        except Exception:  # noqa: BLE001
            pass
        try:
            log_event(
                LogCode.PERSONA,
                session_id=session_id or "-",
                sleep_plan=plan["bedtime"],
                sleep_source=plan["source"],
                night_date=nd,
            )
        except Exception:  # noqa: BLE001
            pass
        return plan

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
