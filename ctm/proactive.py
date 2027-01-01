"""主动行为钩子（M2）：从既有数据里找「值得主动问一句」的意图，过闸门后投递。

设计约束（见 docs/ROADMAP.md §6）：

* **默认关闭**：`proactive.enabled=false` 时不建表、不扫描、不发送。
* **只回原会话**：绝不跨会话/群发；发送失败最多重试 1 次，之后标 `skipped`。
* **意图先落库**：`proactive_intents` 既是审计，也是「同意图只发一次」与 reload 不重发的依据。
* **宿主优先**：宿主插件注册 `on_ctm_proactive_intent(intent)` 时交给宿主（状态 `acked`）；
  宿主回调抛异常只 WARN，降级为「只落库」，不影响主链路。
* **无平台依赖**：发送/回调/时钟/润色全部由调用方注入，单测里断言「没有平台调用」。
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, time as dtime
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from ..config import ProactiveConfig
from . import registry

RETENTION_DAYS = 30
#: 会话 48h 内有活动才考虑主动；超过就没有"原会话"可回了。
ACTIVE_WINDOW_HOURS = 48.0

STATUS_PENDING = "pending"
STATUS_ACKED = "acked"
STATUS_SENT = "sent"
STATUS_EXPIRED = "expired"
STATUS_SKIPPED = "skipped"

KIND_TENSION = "tension"
KIND_PROMISE = "promise"
KIND_FOLLOW_UP = "follow_up"
KIND_CHECK_IN = "check_in"

DEFAULT_PERSONA = "default"


def _tz(name: str) -> ZoneInfo:
    """解析时区；非法时退回 UTC。"""
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def _parse_hhmm(text: str) -> int | None:
    """把 `HH:MM` 解析成分钟数；非法返回 None。"""
    from .timeutil import parse_hhmm

    return parse_hhmm(text)

def in_quiet_hours(
    now: float, text: str, tz_name: str, fuzz_minutes: int = 0
) -> bool:
    """判断时刻是否落在静音时段（支持跨天）；fuzz 为前后缓冲分钟。"""
    parts = str(text or "").replace("－", "-").split("-")
    if len(parts) != 2:
        return False
    start = _parse_hhmm(parts[0])
    end = _parse_hhmm(parts[1])
    if start is None or end is None or start == end:
        return False
    fuzz = max(0, min(240, int(fuzz_minutes or 0)))
    start = (start - fuzz) % 1440
    end = (end + fuzz) % 1440
    local = datetime.fromtimestamp(float(now), _tz(tz_name))
    minute = local.hour * 60 + local.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def day_start(now: float, tz_name: str) -> float:
    """返回当前本地自然日 0 点的时间戳（每日上限/去重按本地日切分）。"""
    local = datetime.fromtimestamp(float(now), _tz(tz_name))
    start = datetime.combine(local.date(), dtime.min, tzinfo=_tz(tz_name))
    return start.timestamp()


def dedupe_key(session_id: str, kind: str, hint: str) -> str:
    """同一会话 + 同一类意图 + 同一句提示 → 同一条意图（持久化去重）。"""
    raw = f"{session_id}|{kind}|{hint.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class ProactiveIntent:
    """一条主动意图（不可变快照）。"""

    id: str
    session_id: str
    persona_key: str
    kind: str
    content_hint: str
    due_at: float
    confidence: float
    reason: str
    created_at: float
    status: str = STATUS_PENDING

    def to_dict(self) -> dict[str, Any]:
        """导出为可 JSON 序列化的字典。"""
        return {
            "id": self.id,
            "session_id": self.session_id,
            "persona_key": self.persona_key,
            "kind": self.kind,
            "content_hint": self.content_hint,
            "due_at": self.due_at,
            "confidence": round(self.confidence, 4),
            "reason": self.reason,
            "created_at": self.created_at,
            "status": self.status,
        }


@dataclass(frozen=True)
class Candidate:
    """闸门之前的一条候选（尚未落库）。"""

    session_id: str
    persona_key: str
    kind: str
    content_hint: str
    confidence: float
    reason: str


def compose_message(intent: ProactiveIntent, tone: dict | None = None) -> str:
    """默认模板：用 content_hint 组装一句主动问候（无随机文本）。

    tone 来自 persona 的场景渲染（warmth / conciseness）；没有 tone 时输出与旧版逐字一致。
    没有润色模型时也通过 tone 让状态层的倾向体现在模板措辞里。
    """
    hint = intent.content_hint.strip().rstrip("。！？!?")
    style = tone if isinstance(tone, dict) else {}
    warm = style.get("warmth") == "warm"
    concise = style.get("conciseness") == "concise"
    if warm:
        if intent.kind == KIND_PROMISE:
            return f"你之前说「{hint}」，我一直惦记着，后来怎么样了？"
        if intent.kind == KIND_FOLLOW_UP:
            return f"上次你说「{hint}」，我有点好奇，现在进展怎么样？"
        if intent.kind == KIND_CHECK_IN:
            return "好久没聊了，最近还好吗？我一直惦记着你。"
        return f"最近聊到「{hint}」，我有点惦记，你还好吗？"
    if concise:
        if intent.kind == KIND_PROMISE:
            return f"「{hint}」后来怎么样了？"
        if intent.kind == KIND_FOLLOW_UP:
            return f"「{hint}」现在进展如何？"
        if intent.kind == KIND_CHECK_IN:
            return "最近怎么样？"
        return f"「{hint}」还好吗？"
    if intent.kind == KIND_PROMISE:
        return f"你之前说「{hint}」，后来怎么样了？"
    if intent.kind == KIND_FOLLOW_UP:
        return f"上次提到「{hint}」，现在进展如何？"
    if intent.kind == KIND_CHECK_IN:
        return "好久没聊了，最近怎么样？"
    return f"最近那次聊到「{hint}」，还好吗？"


class ProactiveManager:
    """候选 → 闸门 → 落库 → 投递。所有外部能力都是注入的。"""

    def __init__(
        self,
        store: Any,
        lt_store: Any,
        cfg: ProactiveConfig,
        *,
        clock: Callable[[], float] = time.time,
        sender: Callable[[str, str], Awaitable[bool]] | None = None,
        host_dispatch: Callable[[ProactiveIntent], Awaitable[bool]] | None = None,
        persona_getter: Callable[[str], Awaitable[str]] | None = None,
        character_getter: Callable[[str], Any] | None = None,
        polish: Callable[[str, str], Awaitable[str | None]] | None = None,
        scene_renderer: Callable[[str, Any], Awaitable[str]] | None = None,
        session_resolver: Callable[[str], str] | None = None,
        qzone_publisher: Callable[[ProactiveIntent], Awaitable[bool]] | None = None,
        log: Callable[..., None] | None = None,
    ) -> None:
        """初始化。

        Args:
            store: `ctm.store.Store`（意图、关系、会话活动、plugin_meta）。
            lt_store: 长期记忆 store（`follow_up` 候选源）；可为 None。
            cfg: 主动行为配置。
            clock: 时钟，测试注入假时钟。
            sender: `async (session_id, text) -> bool`，CTM 自发送。
            host_dispatch: `async (intent) -> bool`，宿主插件接管。
            persona_getter: `async (session_id) -> persona_key`。
            character_getter: `(persona_key) -> CharacterState | None`，精力门用。
            polish: `async (session_id, text) -> text | None`，可选润色。
            session_resolver: 把共享记忆 scope 的 `shared:<alias>` 解析回真实平台会话。
            qzone_publisher: 可选；主动意图送达后同步发 QQ 空间，返回是否成功。
            log: 结构化日志回调。
        """
        self._store = store
        self._lt_store = lt_store
        self._cfg = cfg
        self._clock = clock
        self._sender = sender
        self._host = host_dispatch
        self._persona_getter = persona_getter
        self._character_getter = character_getter
        self._polish = polish
        self._scene_renderer = scene_renderer
        self._resolve_session = session_resolver
        self._qzone_publisher = qzone_publisher
        self._log = log or (lambda *args, **kwargs: None)

    # ------------------------------------------------------------------ 扫描
    async def collect_candidates(self, now: float) -> list[Candidate]:
        """从关系/承诺/任务里收集候选；同一会话同类只保留置信度最高的一条。"""
        best: dict[tuple[str, str], Candidate] = {}
        configured = set(self._cfg.sources or ())
        relationships = self._store.list_relationships(limit=200)

        if KIND_TENSION in configured:
            for row in relationships:
                tension = float(row.get("tension") or 0.0)
                if tension < self._cfg.tension_threshold:
                    continue
                session_id = str(row.get("session_id") or "")
                if not session_id:
                    continue
                hint = self._store.latest_topic_title(session_id) or "最近那次聊天"
                candidate = Candidate(
                    session_id=session_id,
                    persona_key=await self._persona(session_id),
                    kind=KIND_TENSION,
                    content_hint=hint[:80],
                    confidence=min(1.0, max(0.0, tension)),
                    reason=f"tension={tension:.2f}",
                )
                _keep_best(best, candidate)

        if KIND_PROMISE in configured:
            for row in relationships:
                session_id = str(row.get("session_id") or "")
                if not session_id:
                    continue
                promises = row.get("pending_promises")
                if not isinstance(promises, list):
                    continue
                for promise in promises:
                    if not isinstance(promise, dict) or promise.get("done"):
                        continue
                    text = str(promise.get("text") or "").strip()
                    if not text:
                        continue
                    try:
                        created_at = float(promise.get("created_at") or 0.0)
                    except (TypeError, ValueError):
                        created_at = 0.0
                    # 太老的“明天见”类承诺不再当作可追问的主动意图。
                    if created_at > 0 and now - created_at > 14 * 86400:
                        continue
                    candidate = Candidate(
                        session_id=session_id,
                        persona_key=await self._persona(session_id),
                        kind=KIND_PROMISE,
                        content_hint=text[:80],
                        confidence=0.9,
                        reason="pending_promise",
                    )
                    _keep_best(best, candidate)

        tasks: list[dict[str, Any]] = []
        if KIND_FOLLOW_UP in configured and self._lt_store is not None:
            try:
                tasks = self._lt_store.list_by_kind(
                    "task", statuses=("active",), limit=100, now=now
                )
            except Exception:  # noqa: BLE001 - 候选源失败不影响其它源
                tasks = []
            for row in tasks:
                session_id = str(row.get("source_session") or "")
                if not session_id or session_id.startswith("shared:"):
                    fallback = session_id or str(row.get("scope_id") or "")
                    if self._resolve_session is not None and fallback:
                        try:
                            session_id = str(self._resolve_session(fallback) or "")
                        except Exception:  # noqa: BLE001
                            session_id = ""
                if not session_id or ":" not in session_id or session_id.startswith("shared:"):
                    continue
                hint = str(row.get("content") or "").strip()
                if not hint:
                    continue
                candidate = Candidate(
                    session_id=session_id,
                    persona_key=await self._persona(session_id),
                    kind=KIND_FOLLOW_UP,
                    content_hint=hint[:80],
                    confidence=min(
                        1.0, float(row.get("importance") or 0.5) + 0.2
                    ),
                    reason="lt_task",
                )
                _keep_best(best, candidate)

        if "silence" in configured:
            try:
                recent = getattr(self._store, "recent_sessions", None)
                rows = list(recent(limit=200) or []) if callable(recent) else []
            except Exception:  # noqa: BLE001
                rows = []
            for row in rows:
                session_id = str(row.get("session_id") or "")
                if not session_id or session_id.startswith("shared:") or ":" not in session_id:
                    continue
                if not self._store.session_last_active(session_id):
                    continue
                try:
                    hint = self._store.latest_topic_title(session_id) or "最近怎么样"
                except Exception:  # noqa: BLE001
                    hint = "最近怎么样"
                candidate = Candidate(
                    session_id=session_id,
                    persona_key=await self._persona(session_id),
                    kind=KIND_CHECK_IN,
                    content_hint=hint[:80],
                    confidence=0.65,
                    reason="silence",
                )
                _keep_best(best, candidate)

        # M5：宿主注册的候选来源（只读快照，异常已被 registry 吞掉并记 WARN）。
        extension_context = {
            "now": float(now),
            "relationships": relationships,
            "tasks": tasks,
            "sources": tuple(configured),
        }
        for item in registry.collect_candidates(extension_context):
            persona_key = str(item.get("persona_key") or "")
            if not persona_key:
                persona_key = await self._persona(item["session_id"])
            _keep_best(
                best,
                Candidate(
                    session_id=item["session_id"],
                    persona_key=persona_key,
                    kind=item["kind"],
                    content_hint=item["content_hint"],
                    confidence=float(item["confidence"]),
                    reason=item["reason"],
                ),
            )
        return list(best.values())

    async def _persona(self, session_id: str) -> str:
        if self._persona_getter is None:
            return DEFAULT_PERSONA
        try:
            key = await self._persona_getter(session_id)
        except Exception:  # noqa: BLE001
            return DEFAULT_PERSONA
        return str(key or DEFAULT_PERSONA)

    # ------------------------------------------------------------------ 闸门
    def check_gates(
        self, candidate: Candidate, now: float
    ) -> tuple[bool, str]:
        """按 ROADMAP §6.3 的顺序逐道闸门判定；返回 `(是否通过, 原因码)`。"""
        cfg = self._cfg
        if not cfg.enabled:
            return False, "disabled"
        # 平台白名单（2026-12-08 报告 4.1）：只允许指定通道主动，避免 webchat 的
        # 意图被发到 QQ/微信等其它通道（session 前缀就是平台名）。
        platform = candidate.session_id.split(":", 1)[0] if candidate.session_id else ""
        if cfg.allowed_platforms and platform not in cfg.allowed_platforms:
            return False, "platform_filtered"
        if in_quiet_hours(
            now, cfg.quiet_hours, cfg.timezone, cfg.quiet_fuzz_minutes
        ):
            return False, "quiet_hours"
        last_active = float(self._store.session_last_active(candidate.session_id) or 0.0)
        if last_active <= 0 or now - last_active > ACTIVE_WINDOW_HOURS * 3600:
            return False, "inactive"
        if now - last_active < cfg.min_silence_hours * 3600:
            return False, "too_recent"
        last_sent = float(
            self._store.get_meta(self._last_sent_key(candidate.session_id), 0.0) or 0.0
        )
        if last_sent and now - last_sent < cfg.min_interval_hours * 3600:
            return False, "min_interval"
        if cfg.daily_cap <= 0:
            return False, "daily_cap"
        today = day_start(now, cfg.timezone)
        sent_today = self._store.count_proactive_since(
            candidate.session_id, today, statuses=(STATUS_SENT, STATUS_ACKED)
        )
        if sent_today >= cfg.daily_cap:
            return False, "daily_cap"
        energy = self._energy(candidate.persona_key)
        if energy < cfg.energy_floor:
            return False, "energy_floor"
        if candidate.confidence < cfg.confidence_threshold:
            return False, "low_confidence"
        if self._store.has_proactive_intent(candidate.session_id, candidate.kind, today):
            return False, "dedupe_daily"
        return True, "ok"

    def _energy(self, persona_key: str) -> float:
        if self._character_getter is None:
            return 1.0
        try:
            state = self._character_getter(persona_key)
        except Exception:  # noqa: BLE001 - 读不到按满精力处理
            return 1.0
        if state is None:
            return 1.0
        try:
            return float(getattr(state, "energy", 1.0))
        except (TypeError, ValueError):
            return 1.0

    @staticmethod
    def _last_sent_key(session_id: str) -> str:
        return f"proactive:last_sent:{session_id}"

    # ------------------------------------------------------------------ 执行
    async def run_once(self, now: float | None = None) -> dict[str, Any]:
        """扫描一轮：清理过期 → 候选 → 闸门 → 落库 → 投递。"""
        moment = float(self._clock() if now is None else now)
        summary: dict[str, Any] = {
            "candidates": 0,
            "created": 0,
            "sent": 0,
            "acked": 0,
            "pending": 0,
            "skipped": {},
            "qzone": 0,
            "purged": 0,
        }
        if not self._cfg.enabled:
            return summary
        cutoff = moment - RETENTION_DAYS * 86400
        try:
            summary["purged"] = self._store.purge_proactive_intents(cutoff)
        except Exception:  # noqa: BLE001 - 清理失败不阻断扫描
            pass
        candidates = await self.collect_candidates(moment)
        summary["candidates"] = len(candidates)
        for candidate in candidates:
            ok, reason = self.check_gates(candidate, moment)
            if not ok:
                summary["skipped"][reason] = (
                    int(summary["skipped"].get(reason, 0)) + 1
                )
                continue
            intent = self._persist(candidate, moment)
            if intent is None:
                summary["skipped"]["dedupe_hint"] = (
                    int(summary["skipped"].get("dedupe_hint", 0)) + 1
                )
                continue
            summary["created"] += 1
            status = await self._deliver(intent, moment)
            if status == STATUS_SENT:
                summary["sent"] += 1
            elif status == STATUS_ACKED:
                summary["acked"] += 1
            else:
                summary["pending"] += 1
            if (
                status in (STATUS_SENT, STATUS_ACKED)
                and self._qzone_publisher is not None
            ):
                try:
                    if bool(await self._qzone_publisher(intent)):
                        summary["qzone"] = int(summary.get("qzone") or 0) + 1
                except Exception as exc:  # noqa: BLE001 - 空间发布失败不影响聊天主动消息
                    self._log(
                        "WARN_PROACTIVE_QZONE",
                        session_id=intent.session_id,
                        error=str(exc),
                    )
        return summary

    def _persist(self, candidate: Candidate, now: float) -> ProactiveIntent | None:
        """落库一条 pending 意图；唯一键冲突返回 None。"""
        hint = candidate.content_hint.strip()
        intent = ProactiveIntent(
            id=uuid.uuid4().hex,
            session_id=candidate.session_id,
            persona_key=candidate.persona_key,
            kind=candidate.kind,
            content_hint=hint,
            due_at=now,
            confidence=candidate.confidence,
            reason=candidate.reason,
            created_at=now,
            status=STATUS_PENDING,
        )
        try:
            inserted = self._store.insert_proactive_intent(
                intent_id=intent.id,
                session_id=intent.session_id,
                persona_key=intent.persona_key,
                kind=intent.kind,
                content_hint=hint,
                due_at=intent.due_at,
                confidence=intent.confidence,
                reason=intent.reason,
                dedupe_key=dedupe_key(intent.session_id, intent.kind, hint),
                created_at=now,
                status=STATUS_PENDING,
            )
        except Exception:  # noqa: BLE001 - 落库失败就不投递
            return None
        return intent if inserted else None

    async def _deliver(self, intent: ProactiveIntent, now: float) -> str:
        """宿主优先 → 自发送（失败重试 1 次）→ 只落库。"""
        if self._host is not None:
            try:
                handled = bool(await self._host(intent))
            except Exception as exc:  # noqa: BLE001 - 宿主异常只降级
                self._log(
                    "WARN_PROACTIVE_CALLBACK",
                    session_id=intent.session_id,
                    error=str(exc),
                )
                return STATUS_PENDING
            if handled:
                self._store.update_proactive_status(intent.id, STATUS_ACKED)
                self._mark_sent(intent, now)
                return STATUS_ACKED
        if not self._cfg.self_send:
            return STATUS_PENDING
        if self._sender is None:
            return STATUS_PENDING
        text = await self._compose(intent)
        for _attempt in range(2):
            try:
                sent = bool(await self._sender(intent.session_id, text))
            except Exception as exc:  # noqa: BLE001 - 发送失败最多重试一次
                self._log(
                    "WARN_PROACTIVE_SEND",
                    session_id=intent.session_id,
                    error=str(exc),
                )
                sent = False
            if sent:
                self._store.update_proactive_status(
                    intent.id, STATUS_SENT, sent_at=now
                )
                self._mark_sent(intent, now)
                return STATUS_SENT
        self._store.update_proactive_status(intent.id, STATUS_SKIPPED)
        self._log("WARN_PROACTIVE_SEND", session_id=intent.session_id, error="gave_up")
        return STATUS_SKIPPED

    def _mark_sent(self, intent: ProactiveIntent, now: float) -> None:
        """记发送标记，供 on_message 判断是否 proactive_followup（只消费一次）。"""
        try:
            self._store.set_meta(
                f"last_proactive_sent:{intent.session_id}",
                {"sent_at": float(now), "intent_id": str(intent.id)},
            )
            self._store.set_meta(self._last_sent_key(intent.session_id), now)
        except Exception:  # noqa: BLE001
            pass

    async def _compose(self, intent: ProactiveIntent) -> str:
        """模板组装；场景人格片段作为临时提示传给润色，失败回退模板。"""
        scene = ""
        tone: dict | None = None
        if self._scene_renderer is not None:
            try:
                raw = await self._scene_renderer(intent.session_id, intent)
                if isinstance(raw, dict):
                    scene = str(raw.get("prompt") or "")
                    if isinstance(raw.get("style"), dict):
                        tone = raw["style"]
                else:
                    scene = str(raw or "")
            except Exception as exc:  # noqa: BLE001 - 场景渲染失败不阻断，回退模板
                self._log(
                    "WARN_PROACTIVE_SCENE",
                    session_id=intent.session_id,
                    error=str(exc),
                )
                scene = ""
        # 无润色模型时也必须让 persona 倾向影响模板（简单变体，不是固定文案绕过）。
        template = compose_message(intent, tone=tone)
        if self._polish is None or not self._cfg.polish_provider_id:
            return template
        prompt = f"{scene}\n\n{template}" if scene else template
        try:
            polished = await self._polish(intent.session_id, prompt)
        except Exception as exc:  # noqa: BLE001 - 润色失败回退模板
            self._log(
                "WARN_PROACTIVE_POLISH",
                session_id=intent.session_id,
                error=str(exc),
            )
            return template
        return (polished or "").strip() or template


def _keep_best(best: dict[tuple[str, str], Candidate], candidate: Candidate) -> None:
    """同一 (会话, 类型) 只保留置信度最高的一条候选。"""
    key = (candidate.session_id, candidate.kind)
    current = best.get(key)
    if current is None or candidate.confidence > current.confidence:
        best[key] = candidate
