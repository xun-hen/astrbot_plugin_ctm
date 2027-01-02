"""长期记忆门面：召回、异步入队抽取、管理操作。

约束：

* 召回失败只返回 None，绝不抛出到 hook；
* 抽取在单 worker 中串行执行，队列有界，小时预算可配；
* 作用域：`user = platform:sender`、`group = platform:group`，群聊可同时读两者；
* 注入内容由插件层写入 `extra_user_content_parts` 并标记为临时，不落历史。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time
import uuid
from collections import deque
from dataclasses import replace
from typing import Any, Awaitable, Callable

from .config import LongTermConfig
from .extractor import (
    MemoryCandidate,
    build_prompt,
    is_sensitive,
    parse_candidates,
    sanitize_memory_text,
)
from .retriever import Retriever, estimate_tokens
from .store import LongTermStore

QUEUE_MAXSIZE = 256
#: 回顾/年度总结类问题：提高事件记忆权重，避免只召回固定画像/偏好。
_REVIEW_QUERY_RE = re.compile(
    r"年度总结|年终|今年|这一年|一年来|一年|回顾|回忆|印象深|去年|总结一下|年度|"
    r"长期记忆|记忆里|你记得|记得什么|记得哪些|发生过什么|有什么记忆|存档|往事|"
    r"year[\s-]?end|year in review|anniversary",
    re.I,
)
EXTRACT_TIMEOUT_SECONDS = 30.0
RECALL_CANDIDATE_LIMIT = 200
VALID_KINDS = ("profile", "preference", "event", "task", "fact")

_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)

# 形如 `judge_min_message_length=6` / `version: 0.4.2` 的配置类事实：取等号前的键名做兜底槽位，
# 使「同键新值」覆盖旧值而不是两条并存（问题 2）。
_CONFIG_SLOT_RE = re.compile(r"^\s*([a-zA-Z][\w.]*)\s*[=:：]\s*.+")
# 疑似易过期的事实：配置键=值，或含版本号。
_STALE_FACT_RE = re.compile(r"(?:[a-zA-Z][\w.]*\s*[=:：]\s*\d|(?:^|\s)v?\d+\.\d+)")
#: 易过期事实（版本/配置类）的默认存活天数；过期后不再召回（真机五条版本事实互相打脸）。
FACT_TTL_DAYS = 7.0

ProviderGetter = Callable[[str], Awaitable[Any]]
RevisionGetter = Callable[[str], int]


def _ttl_days(cfg: LongTermConfig, kind: str) -> int:
    """按记忆类型取 TTL 天数；0 表示永久。"""
    return int(
        getattr(
            cfg,
            {
                "event": "ttl_event_days",
                "task": "ttl_task_days",
                "preference": "ttl_preference_days",
                "fact": "ttl_fact_days",
                "profile": "ttl_profile_days",
            }.get(kind, "ttl_fact_days"),
            0,
        )
        or 0
    )


def _expiry_for(
    cfg: LongTermConfig, kind: str, content: str, now: float
) -> float | None:
    """新记忆的到期时间；易过期的事实类再取更短的 7 天。"""
    days = _ttl_days(cfg, kind)
    if kind == "fact" and _looks_stale_fact(content):
        days = min(days, int(FACT_TTL_DAYS)) if days > 0 else int(FACT_TTL_DAYS)
    return now + days * 86400.0 if days > 0 else None


def _normalize(text: str) -> str:
    return _PUNCT_RE.sub("", (text or "").lower())


def _fallback_slot(content: str) -> str:
    """给没有显式 slot_key 的 `key=value` / `key: value` 事实推导兜底槽位。

    Args:
        content: 已净化的记忆正文。

    Returns:
        等号/冒号前的键名（小写）；不匹配时返回空串。
    """
    match = _CONFIG_SLOT_RE.match((content or "").strip())
    if match:
        return match.group(1).lower()
    # 版本类事实（「ctm v0.8.0 已测」「插件版本 0.7.2」）天然是单值属性：
    # 没有显式槽位时给一个稳定 key，才能走「同槽位覆盖旧值」而不是五条并存。
    text = (content or "").strip()
    if _STALE_FACT_RE.search(text) and re.search(r"版本|已装|安装|升级", text):
        return "plugin_version" if re.search(r"ctm|插件", text, re.IGNORECASE) else "version"
    return ""


def _looks_stale_fact(content: str) -> bool:
    """判断一条事实是否像「易过期的配置/版本事实」。"""
    return bool(_STALE_FACT_RE.search(content or ""))


def _char_overlap(left: str, right: str) -> float:
    """字符 2-gram 的 Overlap 系数，用于判定两条记忆是否"几乎同义"。"""
    a = _bigrams(left)
    b = _bigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _bigrams(text: str) -> set[str]:
    cleaned = _PUNCT_RE.sub("", (text or "").lower())
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[index : index + 2] for index in range(len(cleaned) - 1)}


def _is_test_session(session_id: str) -> bool:
    """判断是否测试/探针会话（这类会话不参与长期记忆抽取，见问题 8）。"""
    lowered = (session_id or "").lower()
    return any(marker in lowered for marker in TEST_SESSION_MARKERS)


#: 两条记忆的重叠度达到它才合并（低于它仍视为不同事实）。
SIMILAR_MERGE_THRESHOLD = 0.72
#: 测试/探针会话的特征串：这些会话不参与长期记忆抽取，避免污染统计。
TEST_SESSION_MARKERS = ("probe", "dsh_test", "dsh-probe")
#: 抽取"具体值"（路径 / 版本 / 数字），用于合并时判断新内容是否带来新信息。
_VALUE_RE = re.compile(r"/[\w./\-]+|v?\d+(?:\.\d+)+|\d+", re.IGNORECASE)


def _value_tokens(text: str) -> set[str]:
    """抽取文本里的"具体值"类 token（路径/版本/数字）。"""
    return set(_VALUE_RE.findall((text or "").lower()))


#: 否定/极性词（v0.8.0-preview.3）。
#: 合并只看长度和"值 token"时，「喜欢喝咖啡」→「不喜欢喝咖啡」这种**翻转**
#: 会被当成"更简略的新句"拒绝覆盖，错误旧事实就一直留在库里。
#: 只收不会被普通名词误伤的词（如"无锡""无线"里的"无"不收）。
_NEGATION_WORDS = (
    "不",
    "没",
    "未",
    "别",
    "取消",
    "关闭",
    "禁用",
    "停用",
    "禁止",
    "无需",
    "勿",
)


def _has_negation(text: str) -> bool:
    """文本是否带否定/取消类表述。"""
    lowered = (text or "").lower()
    return any(word in lowered for word in _NEGATION_WORDS)


def _negation_contexts(text: str, window: int = 2) -> list[str]:
    """取否定词前后各 `window` 个字符的片段。"""
    lowered = (text or "").lower()
    contexts: list[str] = []
    for word in _NEGATION_WORDS:
        start = 0
        while True:
            index = lowered.find(word, start)
            if index < 0:
                break
            contexts.append(
                lowered[max(0, index - window) : index + len(word) + window]
            )
            start = index + len(word)
    return contexts


def _negation_flip(old: str, new: str) -> bool:
    """新旧内容是否在**同一个谓词**上翻转了否定。

    只比"有没有否定词"会把「用户不常喝咖啡，喜欢茶」→「用户喜欢茶」也判成翻转，
    从而丢掉前半句（2026-12-02 报告 P3-2）。这里要求：与否定词**相邻**（前后 1 个
    字符内）的 2-gram 在另一句里也出现 —— 即确实是同一个谓词被加了/去了否定，
    而不是"共享主语"就算翻转。
    """
    if _has_negation(old) == _has_negation(new):
        return False
    negated, positive = (old, new) if _has_negation(old) else (new, old)
    shared = _bigrams(positive)
    if not shared:
        return False
    cleaned = _PUNCT_RE.sub("", (negated or "").lower())
    for word in _NEGATION_WORDS:
        start = 0
        while True:
            index = cleaned.find(word, start)
            if index < 0:
                break
            for position in range(
                max(0, index - 1),
                min(len(cleaned) - 1, index + len(word) + 1),
            ):
                if cleaned[position : position + 2] in shared:
                    return True
            start = index + len(word)
    return False


def _should_overwrite(old: str, new: str) -> bool:
    """合并命中时是否用新内容覆盖旧内容。

    旧内容更丰富（更长）且新内容没带来任何新「值」时**不覆盖**，避免
    「更简略的新句覆盖信息更全的旧句」把端口/路径/TLS 等细节冲掉（复核 P2）。

    例外（v0.8.0-preview.3）：新旧内容**否定极性不同**时必须覆盖，否则
    「用户喜欢喝咖啡」→「用户不喜欢喝咖啡」会被判成"没带来新值"而丢弃。
    """
    if new == old:
        return False
    if _negation_flip(old, new):
        return True
    if len(new) >= len(old):
        return True
    # 新内容更短：只有引入了旧内容缺的「值」（路径/版本/数字）才覆盖。
    return bool(_value_tokens(new) - _value_tokens(old))


def _dedupe_hash(
    scope_type: str,
    scope_id: str,
    kind: str,
    slot_key: str,
    content: str,
) -> str:
    # 有槽位时**不把 content 算进 hash**：槽位就是身份，content 只是当前值，
    # 换措辞也要落到同一行上覆盖（2026-12-02 报告 P2-1）。
    if slot_key:
        raw = f"{scope_type}|{scope_id}|{kind}|{slot_key}"
    else:
        raw = f"{scope_type}|{scope_id}|{kind}|{_normalize(content)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class LongTermMemory:
    """长期记忆的统一入口。"""

    def __init__(
        self,
        store: LongTermStore,
        cfg: LongTermConfig,
        provider_getter: ProviderGetter,
        revision_getter: RevisionGetter | None = None,
    ) -> None:
        """初始化。

        Args:
            store: 持久层。
            cfg: 配置快照。
            provider_getter: 异步函数，接收 `session_id` 返回 chat provider。
            revision_getter: 可选；读取会话修订号，用于丢弃过期归档任务。
        """
        self.store = store
        self.cfg = cfg
        self._provider_getter = provider_getter
        self._revision_getter = revision_getter
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._worker: asyncio.Task | None = None
        self._closed = False
        self._turns: dict[str, int] = {}
        self._calls: dict[str, deque[float]] = {}
        #: 最近一次召回的可观测快照（供插件层写结构化日志；无命中时为 None）。
        self.last_recall: dict[str, Any] | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        """启动后台抽取 worker。"""
        if self._closed:
            return
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._worker_loop())

    async def close(self) -> None:
        """取消 worker；积压任务直接丢弃（学习信号可丢，不能阻塞卸载）。"""
        self._closed = True
        if self._worker is None:
            return
        self._worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._worker
        self._worker = None
        self._queue = None

    def apply_lifecycle(self, now: float | None = None) -> int:
        """把到期记忆转为 dormant（不注入）；幂等、只改状态不删行。"""
        try:
            return int(self.store.expire_due(now) or 0)
        except Exception:  # noqa: BLE001
            return 0

    # ------------------------------------------------------------------ recall
    async def recall(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        query: str,
        max_tokens: int | None = None,
    ) -> str | None:
        """召回本轮相关记忆并渲染为 Prompt 块。

        Args:
            session_id: 会话键（unified_msg_origin）。
            platform_id: 平台实例 ID。
            sender_id: 发送者 ID。
            group_id: 群 ID；私聊为空。
            is_group: 是否群聊。
            query: 用户当前消息。

        Returns:
            渲染后的记忆块；无命中或失败时返回 None。
        """
        if not (self.cfg.enabled and self.cfg.recall_enabled):
            return None
        if len(query or "") < 2:
            return None
        try:
            # 召回是同步 SQLite 读；放到线程池执行，避免大库阻塞事件循环（问题：同步 SQL）。
            return await asyncio.wait_for(
                asyncio.to_thread(
                    self._build_recall_text,
                    platform_id=platform_id,
                    sender_id=sender_id,
                    group_id=group_id,
                    is_group=is_group,
                    query=query,
                    max_tokens=max_tokens,
                ),
                timeout=self.cfg.recall_timeout_ms / 1000.0,
            )
        except asyncio.TimeoutError:
            self.last_recall = {
                "degraded": True,
                "reason": "timeout",
                "strategy": "empty",
                "hits": 0,
                "injected": 0,
                "ids": [],
                "scores": [],
                "usage": [],
                "cut": 0,
                "dropped": [],
                "explored": False,
                "rows": [],
            }
            return None
        except Exception as exc:  # noqa: BLE001 - 召回绝不影响回复
            self.last_recall = {
                "degraded": True,
                "reason": f"{type(exc).__name__}: {exc}"[:200],
                "strategy": "empty",
                "hits": 0,
                "injected": 0,
                "ids": [],
                "scores": [],
                "usage": [],
                "cut": 0,
                "dropped": [],
                "explored": False,
                "rows": [],
            }
            return None

    def _build_recall_text(
        self,
        *,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        query: str,
        max_tokens: int | None = None,
    ) -> str | None:
        scopes = self._scopes(
            platform_id, sender_id, group_id, is_group, self.cfg
        )
        if not scopes:
            return None
        now = time.time()
        self.apply_lifecycle(now)
        rows: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            rows.extend(
                self.store.list_scope(
                    scope_type,
                    scope_id,
                    statuses=("active",),
                    limit=RECALL_CANDIDATE_LIMIT,
                )
            )
        rows = [row for row in rows if self._not_expired(row, now)]
        if not rows:
            return None
        # 单一预算：调用方（插件层）把「总预算 - 短期记忆已用」传进来，避免
        # 短期记忆空着却把长期记忆卡在固定 800 tokens（问题 11）。
        cfg = self.cfg
        if max_tokens is not None:
            cfg = replace(cfg, recall_max_tokens=max(0, int(max_tokens)))
        if cfg.recall_max_tokens <= 0:
            return None
        result = Retriever(cfg).select(
            rows,
            query=query,
            now=now,
            review_mode=bool(_REVIEW_QUERY_RE.search(query or "")),
        )
        if result.empty:
            self.last_recall = {
                "query": query,
                "scopes": [f"{a}:{b}" for a, b in scopes],
                "strategy": "bm25+mmr" if cfg.recall_bm25_enabled else "overlap",
                "hits": result.hits,
                "injected": 0,
                "ids": [],
                "scores": [],
                "usage": [],
                "cut": 0,
                "dropped": result.dropped[:10],
                "explored": False,
                "degraded": False,
                "rows": [],
            }
            return None
        self.last_recall = {
            "query": query,
            "scopes": [f"{a}:{b}" for a, b in scopes],
            "strategy": "bm25+mmr" if cfg.recall_bm25_enabled else "overlap",
            "hits": result.hits,
            "injected": len(result.rows),
            "ids": [str(row.get("id") or "")[:8] for row in result.rows],
            "scores": result.scores,
            "usage": [int(row.get("use_count") or 0) for row in result.rows],
            "cut": 1 if result.dropped else 0,
            "dropped": result.dropped[:10],
            "explored": bool(result.explored),
            "degraded": False,
            "rows": [
                {
                    "id": str(row.get("id") or ""),
                    "kind": str(row.get("kind") or ""),
                    "content": str(row.get("content") or ""),
                    "score": float(score or 0.0),
                    "slot_key": str(row.get("slot_key") or ""),
                    "importance": float(row.get("importance") or 0.0),
                    "updated_at": float(row.get("updated_at") or 0.0),
                    "use_count": int(row.get("use_count") or 0),
                    "scope_type": str(row.get("scope_type") or ""),
                }
                for row, score in zip(result.rows, result.scores)
            ],
        }
        # 自动注入不算“使用强化”：只有显式 search/工具调用才 touch（计划 Phase 1）。
        return result.text

    # ------------------------------------------------------------------ write
    def observe_turn(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        user_text: str,
        assistant_text: str,
        revision: int = 0,
        turn_id: str = "",
    ) -> None:
        """在回复完成后调度一次抽取（同步、非阻塞）。

        Args:
            session_id: 会话键。
            platform_id: 平台实例 ID。
            sender_id: 发送者 ID。
            group_id: 群 ID。
            is_group: 是否群聊。
            user_text: 用户消息。
            assistant_text: 助手回复。
        """
        try:
            if not (self.cfg.enabled and self.cfg.extract_enabled):
                return
            if _is_test_session(session_id):
                # 测试/探针会话不落长期记忆，避免污染统计（问题 8）。
                return
            if len(user_text or "") + len(assistant_text or "") < (
                self.cfg.extract_min_chars
            ):
                return
            counter = self._turns.get(session_id, 0) + 1
            self._turns[session_id] = counter
            if len(self._turns) > 5000:
                self._turns.clear()
            if counter % self.cfg.extract_every_n_turns != 0:
                return
            scopes = self._scopes(
                platform_id, sender_id, group_id, is_group, self.cfg
            )
            if not scopes:
                return
            job = {
                "session_id": session_id,
                "platform_id": platform_id,
                "sender_id": sender_id,
                "group_id": group_id,
                "scopes": scopes,
                "user_text": user_text,
                "assistant_text": assistant_text,
                "revision": int(revision or 0),
                "turn_id": str(turn_id or ""),
            }
            self._enqueue(job)
        except Exception:  # noqa: BLE001
            return

    def _enqueue(self, job: dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            return
        if self._worker is None or self._worker.done():
            self._worker = loop.create_task(self._worker_loop())

    async def _worker_loop(self) -> None:
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            try:
                await self._process_job(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._queue.task_done()

    def _job_still_valid(self, job: dict[str, Any]) -> bool:
        """会话回滚/清空后修订号已变，旧归档任务必须作废。"""
        if self._revision_getter is None:
            return True
        try:
            current = int(self._revision_getter(str(job.get("session_id") or "")) or 0)
        except Exception:  # noqa: BLE001
            return True
        return int(job.get("revision") or 0) == current

    async def _process_job(self, job: dict[str, Any]) -> None:
        session_id = str(job["session_id"])
        if not self._job_still_valid(job):
            return
        if not self._allow_call(session_id):
            return
        provider = await self._provider_getter(session_id)
        if provider is None:
            return
        system_prompt, user_prompt = build_prompt(
            dialogue="",
            user_text=str(job["user_text"]),
            assistant_text=str(job["assistant_text"]),
            max_candidates=self.cfg.extract_max_candidates,
        )
        try:
            response = await asyncio.wait_for(
                provider.text_chat(
                    system_prompt=system_prompt,
                    contexts=[{"role": "user", "content": user_prompt}],
                    request_max_retries=1,
                ),
                timeout=EXTRACT_TIMEOUT_SECONDS,
            )
        except Exception:  # noqa: BLE001
            return
        candidates = parse_candidates(
            getattr(response, "completion_text", "") or "",
            self.cfg.extract_max_candidates,
        )
        if self.cfg.block_sensitive:
            candidates = [
                candidate
                for candidate in candidates
                if not is_sensitive(candidate.content)
            ]
        if not self._job_still_valid(job):
            return
        for candidate in candidates:
            try:
                self._apply_candidate(job, candidate)
            except Exception:  # noqa: BLE001
                continue
        for scope_type, scope_id in job["scopes"]:
            self._prune_scope(scope_type, scope_id)

    def _allow_call(self, session_id: str) -> bool:
        if self.cfg.extract_max_calls_per_hour <= 0:
            return False
        now = time.monotonic()
        events = self._calls.setdefault(session_id, deque())
        while events and now - events[0] > 3600:
            events.popleft()
        if len(events) >= self.cfg.extract_max_calls_per_hour:
            return False
        events.append(now)
        return True

    def _try_update_slot(
        self,
        scope_type: str,
        scope_id: str,
        kind: str,
        slot: str,
        content: str,
        confidence: float,
        *,
        importance: float = 0.5,
        job: dict[str, Any] | None = None,
    ) -> bool:
        """同槽位存在时更新；新值与旧值不同则旧行 superseded、新行 active。"""
        if not slot:
            return False
        slot_row = self.store.find_by_slot(scope_type, scope_id, kind, slot)
        if slot_row is None:
            return False
        if confidence < float(slot_row["confidence"]) - 0.1:
            return True
        old_content = str(slot_row.get("content") or "")
        if old_content == content:
            self.store.update(
                str(slot_row["id"]),
                confidence=max(confidence, float(slot_row["confidence"])),
                evidence_count=int(slot_row["evidence_count"]) + 1,
            )
            if job is not None:
                self._attach_evidence(str(slot_row["id"]), job)
            return True
        now = time.time()
        new_id = str(uuid.uuid4())
        new_status = (
            "active"
            if confidence >= self._promote_threshold(kind)
            else "candidate"
        )
        new_row = {
            "id": new_id,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "platform_id": str((job or {}).get("platform_id") or ""),
            "source_session": str((job or {}).get("session_id") or ""),
            "kind": kind,
            "slot_key": slot,
            "content": content,
            "importance": max(float(slot_row.get("importance") or 0), importance),
            "confidence": confidence,
            "status": new_status,
            "source": "auto",
            "dedupe_hash": _dedupe_hash(scope_type, scope_id, kind, slot, content),
            "evidence_count": int(slot_row.get("evidence_count") or 1) + 1,
            "use_count": 0,
            "created_at": now,
            "updated_at": now,
            "last_used_at": None,
            "expires_at": _expiry_for(self.cfg, kind, content, now),
            "ttl_kind": kind,
        }
        # 槽位 dedupe_hash 不含 content；先给旧行换一个历史 hash，释放唯一键给新值。
        self.store.update(
            str(slot_row["id"]),
            dedupe_hash=f"{slot_row.get('dedupe_hash', '')}:superseded:{str(slot_row['id'])[:8]}",
        )
        self.store.insert(new_row)
        self.store.update(
            str(slot_row["id"]),
            status="superseded",
            superseded_by=new_id,
            superseded_at=now,
        )
        self.store.audit(
            memory_id=str(slot_row["id"]),
            scope_type=scope_type,
            scope_id=scope_id,
            action="supersede",
            detail=json.dumps({"by": new_id, "content": content}, ensure_ascii=False),
        )
        self.store.audit(
            memory_id=new_id,
            scope_type=scope_type,
            scope_id=scope_id,
            action="create",
            detail=json.dumps({"content": content}, ensure_ascii=False),
        )
        if job is not None:
            self._attach_evidence(new_id, job)
        return True

    def _try_merge_similar(
        self,
        scope_type: str,
        scope_id: str,
        kind: str,
        content: str,
        confidence: float,
        importance: float,
        *,
        job: dict[str, Any] | None = None,
    ) -> bool:
        """同义条目合并；返回是否命中并处理。"""
        # 同义条目合并（问题 5）：精确 hash 与槽位都没命中时，再找一条高度重合的
        # 现有条目（如「已装 v0.4.2 + meme_manager 5.2.5」与「助手环境已装 v0.4.2
        # 与 meme_manager 5.2.5」），合并证据而不是另起一行。
        similar = self._find_similar_row(scope_type, scope_id, kind, content)
        if similar is not None:
            updates: dict[str, Any] = {
                "evidence_count": int(similar["evidence_count"]) + 1,
                "confidence": min(
                    1.0, max(float(similar["confidence"]), confidence) + 0.03
                ),
                "importance": max(float(similar["importance"]), importance),
            }
            # 合并时若内容不同，用**新证据覆盖旧值**（问题 5）；但更简略的新内容
            # 若无新增「值」则不覆盖，避免丢细节（复核 P2）。
            old_content = str(similar.get("content") or "")
            overwrote = _should_overwrite(old_content, content)
            if overwrote:
                updates["content"] = content
            self.store.update(str(similar["id"]), **updates)
            self.store.audit(
                memory_id=str(similar["id"]),
                scope_type=scope_type,
                scope_id=scope_id,
                action="merge",
                detail=json.dumps(
                    {"content": content, "overwrote": overwrote},
                    ensure_ascii=False,
                ),
            )
            if job is not None:
                self._attach_evidence(str(similar["id"]), job)
            return True

        return False

    def _promote_threshold(self, kind: str) -> float:
        """事件记忆一次经历就值得记住：使用更低的转正阈值。"""
        base = float(self.cfg.extract_promote_threshold)
        if kind == "event":
            return min(
                base,
                float(
                    getattr(
                        self.cfg, "extract_event_promote_threshold", 0.55
                    )
                ),
            )
        return base

    def promote_candidate_events(self) -> int:
        """把历史上因阈值过高卡在 candidate 的事件记忆转正（幂等）。"""
        promoted = 0
        try:
            threshold = self._promote_threshold("event")
            rows = self.store.list_by_kind(
                "event", statuses=("candidate",), limit=2000
            )
        except Exception:  # noqa: BLE001
            return 0
        for row in rows:
            try:
                if float(row.get("confidence") or 0.0) < threshold:
                    continue
                if not self.store.promote_event_candidate(str(row["id"])):
                    continue
                self.store.audit(
                    memory_id=str(row["id"]),
                    scope_type=str(row.get("scope_type") or ""),
                    scope_id=str(row.get("scope_id") or ""),
                    action="promote",
                    actor="migration",
                    detail="event candidate promoted by lower threshold",
                )
                promoted += 1
            except Exception:  # noqa: BLE001
                continue
        return promoted

    def _attach_evidence(self, memory_id: str, job: dict[str, Any]) -> None:
        """把来源对话摘要存到独立证据表（不参与检索）。"""
        try:
            self.store.add_evidence(
                memory_id=memory_id,
                session_id=str(job.get("session_id") or ""),
                turn_id=str(job.get("turn_id") or ""),
                user_text=str(job.get("user_text") or ""),
                assistant_text=str(job.get("assistant_text") or ""),
            )
        except Exception:  # noqa: BLE001 - 证据失败不影响记忆写入
            pass

    def _apply_candidate(
        self,
        job: dict[str, Any],
        candidate: MemoryCandidate,
    ) -> None:
        content = sanitize_memory_text(candidate.content)
        if len(content) < 2:
            return
        scope_type, scope_id = self._candidate_scope(job, candidate.scope)
        if not scope_id:
            return
        confidence = candidate.confidence
        if confidence < self.cfg.extract_confidence_threshold:
            return
        promote_threshold = self._promote_threshold(candidate.kind)
        status = (
            "active"
            if confidence >= promote_threshold
            else "candidate"
        )
        # 没有显式 slot_key 的 `key=value` 事实，用键名做兜底槽位（问题 2/5）：
        # 同键的新值覆盖旧值，而不是"两条并存、都 evidence_count=1"。
        slot = candidate.slot_key or _fallback_slot(content)
        dedupe = _dedupe_hash(
            scope_type, scope_id, candidate.kind, slot, content
        )
        existing = self.store.get_by_hash(dedupe)
        if existing is not None:
            if slot and str(existing.get("content") or "") != content:
                if self._try_update_slot(
                    scope_type, scope_id, candidate.kind, slot, content,
                    confidence, importance=candidate.importance, job=job,
                ):
                    return
            new_confidence = min(1.0, max(existing["confidence"], confidence) + 0.03)
            new_status = existing["status"]
            if new_status in ("dormant", "archived", "superseded", "stale"):
                new_status = "active"
            elif new_status == "candidate" and (
                new_confidence >= promote_threshold
                or (
                    candidate.kind != "event"
                    and int(existing["evidence_count"]) + 1 >= 2
                )
            ):
                new_status = "active"
            updates: dict[str, Any] = {
                "evidence_count": int(existing["evidence_count"]) + 1,
                "confidence": new_confidence,
                "importance": max(float(existing["importance"]), candidate.importance),
                "status": new_status,
                "archived_at": None,
                "dormant_until": None,
                "superseded_by": "",
                "superseded_at": None,
            }
            if new_status == "active":
                updates["expires_at"] = _expiry_for(
                    self.cfg, candidate.kind, str(existing.get("content") or content), time.time()
                )
            # 槽位就是身份：同一槽位的新值直接覆盖（旧行只是上一版的值）。
            old_content = str(existing.get("content") or "")
            if slot and old_content != content:
                updates["content"] = content
            if existing["status"] in ("archived", "dormant", "superseded", "stale"):
                self.store.restore(str(existing["id"]))
            self.store.update(str(existing["id"]), **updates)
            self._attach_evidence(str(existing["id"]), job)
            if new_status != existing["status"]:
                self.store.audit(
                    memory_id=str(existing["id"]),
                    scope_type=scope_type,
                    scope_id=scope_id,
                    action="promote",
                )
            return

        if slot and self._try_update_slot(
            scope_type,
            scope_id,
            candidate.kind,
            slot,
            content,
            confidence,
            importance=candidate.importance,
            job=job,
        ):
            return
        if self._try_merge_similar(
            scope_type,
            scope_id,
            candidate.kind,
            content,
            confidence,
            candidate.importance,
            job=job,
        ):
            return

        now = time.time()
        row = {
            "id": str(uuid.uuid4()),
            "scope_type": scope_type,
            "scope_id": scope_id,
            "platform_id": str(job["platform_id"]),
            "source_session": str(job["session_id"]),
            "kind": candidate.kind,
            "slot_key": slot or None,
            "content": content,
            "importance": candidate.importance,
            "confidence": confidence,
            "status": status,
            "source": "auto",
            "dedupe_hash": dedupe,
            "evidence_count": 1,
            "use_count": 0,
            "created_at": now,
            "updated_at": now,
            "last_used_at": None,
            # 按 kind 的 TTL；版本/配置类事实额外缩短到 7 天。
            "expires_at": _expiry_for(self.cfg, candidate.kind, content, now),
            "ttl_kind": candidate.kind,
        }
        self.store.insert(row)
        self._attach_evidence(str(row["id"]), job)
        self.store.audit(
            memory_id=row["id"],
            scope_type=scope_type,
            scope_id=scope_id,
            action="create",
            detail=json.dumps({"content": content}, ensure_ascii=False),
        )

    def _find_similar_row(
        self,
        scope_type: str,
        scope_id: str,
        kind: str,
        content: str,
        *,
        limit: int = 60,
    ) -> dict[str, Any] | None:
        """在同作用域同类型里找一条与 content 高度重合的现有条目（问题 5）。"""
        try:
            rows = self.store.list_scope(
                scope_type,
                scope_id,
                statuses=("active", "candidate"),
                limit=limit,
            )
        except Exception:  # noqa: BLE001 - 合并失败不阻塞入库
            return None
        best: dict[str, Any] | None = None
        best_score = 0.0
        for row in rows:
            if str(row.get("kind") or "") != kind:
                continue
            score = _char_overlap(content, str(row.get("content") or ""))
            if score > best_score:
                best, best_score = row, score
        return best if best is not None and best_score >= SIMILAR_MERGE_THRESHOLD else None

    def _prune_scope(self, scope_type: str, scope_id: str) -> None:
        rows = self.store.list_scope(
            scope_type,
            scope_id,
            statuses=("active", "candidate"),
            limit=self.cfg.max_items_per_scope + 200,
        )
        if not rows:
            return
        now = time.time()
        cutoff = (
            now - self.cfg.retention_days * 86400
            if self.cfg.retention_days > 0
            else None
        )
        scored: list[tuple[float, dict[str, Any], bool]] = []
        for row in rows:
            updated = float(row.get("updated_at") or now)
            age_days = max(0.0, (now - updated) / 86400.0)
            recency = 0.5 ** (age_days / max(1.0, self.cfg.recall_half_life_days))
            score = (
                float(row.get("importance") or 0) * 0.6
                + recency * 0.3
                + min(int(row.get("use_count") or 0), 5) / 5.0 * 0.1
            )
            expired = cutoff is not None and updated < cutoff
            scored.append((score, row, expired))
        scored.sort(key=lambda entry: entry[0])
        expired_rows = [entry for entry in scored if entry[2]]
        live_rows = [entry for entry in scored if not entry[2]]
        overflow = max(0, len(live_rows) - self.cfg.max_items_per_scope)
        for score, row, expired in expired_rows + live_rows[:overflow]:
            # 归档而不是删除：可从管理页恢复，失败也不会丢旧数据。
            self.store.archive(
                str(row["id"]),
                reason="retention" if expired else "overflow",
            )
            self.store.audit(
                memory_id=str(row["id"]),
                scope_type=scope_type,
                scope_id=scope_id,
                action="prune",
                detail=json.dumps(
                    {"score": round(score, 3), "expired": expired},
                    ensure_ascii=False,
                ),
            )

    # ------------------------------------------------------------------ management
    def _owned_row(self, memory_id: str, platform_id: str, sender_id: str,
                   group_id: str, is_group: bool) -> dict[str, Any] | None:
        row = self.store.get(memory_id)
        if row is None:
            return None
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        if (row.get("scope_type"), row.get("scope_id")) not in scopes:
            return None
        return row

    def archive_item(
        self, memory_id: str, *, platform_id: str, sender_id: str,
        group_id: str, is_group: bool,
    ) -> bool:
        """手动归档一条记忆（保留并可在面板恢复）。"""
        if not self._owned_row(memory_id, platform_id, sender_id, group_id, is_group):
            return False
        return self.store.archive(memory_id, reason="manual")

    def restore_item(
        self, memory_id: str, *, platform_id: str, sender_id: str,
        group_id: str, is_group: bool,
    ) -> bool:
        """恢复 archived / dormant / stale / superseded 记忆并清空 TTL。"""
        if not self._owned_row(memory_id, platform_id, sender_id, group_id, is_group):
            return False
        return self.store.restore(memory_id)

    def detail(
        self, memory_id: str, *, platform_id: str, sender_id: str,
        group_id: str, is_group: bool,
    ) -> dict[str, Any] | None:
        row = self._owned_row(memory_id, platform_id, sender_id, group_id, is_group)
        if row is None:
            return None
        out = dict(row)
        out["evidence"] = self.store.list_evidence(memory_id)
        out["ttl_days"] = _ttl_days(self.cfg, str(row.get("kind") or ""))
        out["expired"] = bool(
            row.get("expires_at") is not None and float(row["expires_at"]) <= time.time()
        )
        return out

    def recall_probe(
        self, *, platform_id: str, sender_id: str, group_id: str,
        is_group: bool, query: str, limit: int = 12,
    ) -> dict[str, Any]:
        """管理页召回测试：返回候选/入选/丢弃原因/分数，不注入也不 touch。"""
        self.apply_lifecycle()
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        rows: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            rows.extend(
                self.store.list_scope(
                    scope_type, scope_id, statuses=("active",),
                    limit=RECALL_CANDIDATE_LIMIT,
                )
            )
        cfg = replace(
            self.cfg,
            recall_max_items=max(1, min(int(limit or 12), 50)),
            recall_max_tokens=4000,
        )
        result = Retriever(cfg).select(rows, query=query or "")
        return {
            "query": query,
            "strategy": "bm25+mmr" if cfg.recall_bm25_enabled else "overlap",
            "scopes": [f"{a}:{b}" for a, b in scopes],
            "hits": result.hits,
            "injected": len(result.rows),
            "ids": [str(row.get("id") or "")[:8] for row in result.rows],
            "scores": result.scores,
            "dropped": result.dropped[:50],
            "explored": bool(result.explored),
            "text": result.text,
        }

    def search(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        query: str,
        scope: str = "auto",
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """检索当前用户可读的记忆。"""
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        if scope in {"user", "group"}:
            scopes = [pair for pair in scopes if pair[0] == scope]
        self.apply_lifecycle()
        rows: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            rows.extend(
                self.store.list_scope(
                    scope_type,
                    scope_id,
                    statuses=("active",),
                    limit=RECALL_CANDIDATE_LIMIT,
                )
            )
        if not rows:
            return []
        cfg = replace(
            self.cfg,
            recall_max_items=max(1, min(limit, 50)),
            recall_max_tokens=4000,
        )
        selected = Retriever(cfg).select(
            rows,
            query=query,
            review_mode=bool(_REVIEW_QUERY_RE.search(query or "")),
        ).rows
        # 显式 search/工具调用才强化 use_count；自动注入不计（计划 Phase 1）。
        try:
            self.store.touch([str(row["id"]) for row in selected])
        except Exception:  # noqa: BLE001
            pass
        return selected

    def save(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        content: str,
        kind: str = "fact",
        slot_key: str = "",
        scope: str = "user",
        importance: float = 0.6,
    ) -> dict[str, Any] | None:
        """显式保存一条记忆（工具/命令调用）。"""
        if not self.cfg.enabled:
            return None
        if self.cfg.block_sensitive and is_sensitive(content):
            return None
        cleaned = sanitize_memory_text(content)
        if len(cleaned) < 2:
            return None
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        if scope in {"user", "group"}:
            scopes = [pair for pair in scopes if pair[0] == scope]
        if not scopes:
            return None
        scope_type, scope_id = scopes[0]
        kind = kind if kind in VALID_KINDS else "fact"
        dedupe = _dedupe_hash(scope_type, scope_id, kind, slot_key, cleaned)
        existing = self.store.get_by_hash(dedupe)
        if existing is not None:
            self.store.update(
                str(existing["id"]),
                evidence_count=int(existing["evidence_count"]) + 1,
                confidence=min(1.0, float(existing["confidence"]) + 0.05),
                status="active",
            )
            return self.store.get(str(existing["id"]))
        now = time.time()
        row = {
            "id": str(uuid.uuid4()),
            "scope_type": scope_type,
            "scope_id": scope_id,
            "platform_id": platform_id,
            "source_session": session_id,
            "kind": kind,
            "slot_key": slot_key or None,
            "content": cleaned,
            "importance": max(0.0, min(1.0, importance)),
            "confidence": 0.95,
            "status": "active",
            "source": "tool",
            "dedupe_hash": dedupe,
            "evidence_count": 1,
            "use_count": 0,
            "created_at": now,
            "updated_at": now,
            "last_used_at": None,
            "expires_at": _expiry_for(self.cfg, kind, cleaned, now),
            "ttl_kind": kind,
        }
        self.store.insert(row)
        self.store.audit(
            memory_id=row["id"],
            scope_type=scope_type,
            scope_id=scope_id,
            action="create",
            actor="tool",
            detail=json.dumps({"content": cleaned}, ensure_ascii=False),
        )
        return row

    def forget(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        memory_id: str = "",
        slot_key: str = "",
        query: str = "",
        scope: str = "auto",
    ) -> int:
        """删除记忆；返回删除条数。"""
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        if memory_id:
            row = self.store.get(memory_id)
            if row is None:
                return 0
            if (row["scope_type"], row["scope_id"]) not in scopes:
                return 0
            self.store.delete(memory_id)
            self.store.audit(
                memory_id=memory_id,
                scope_type=str(row["scope_type"]),
                scope_id=str(row["scope_id"]),
                action="forget",
                actor="tool",
            )
            return 1
        if scope in {"user", "group"}:
            scopes = [pair for pair in scopes if pair[0] == scope]
        targets: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            for row in self.store.list_scope(
                scope_type,
                scope_id,
                statuses=("active", "candidate"),
                limit=RECALL_CANDIDATE_LIMIT,
            ):
                if slot_key and row.get("slot_key") != slot_key:
                    continue
                if query and query.lower() not in str(row.get("content", "")).lower():
                    continue
                targets.append(row)
        for row in targets:
            self.store.delete(str(row["id"]))
            self.store.audit(
                memory_id=str(row["id"]),
                scope_type=str(row["scope_type"]),
                scope_id=str(row["scope_id"]),
                action="forget",
                actor="tool",
            )
        return len(targets)

    def list_items(
        self,
        *,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """列出当前用户可读的记忆（命令展示用）。"""
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        rows: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            rows.extend(
                self.store.list_scope(
                    scope_type,
                    scope_id,
                    statuses=("active", "candidate"),
                    limit=limit,
                )
            )
        rows.sort(key=lambda row: float(row.get("updated_at") or 0), reverse=True)
        return rows[:limit]

    def stats(self) -> dict[str, Any]:
        """返回存储巡检信息。"""
        scopes = self.store.list_scopes(limit=50)
        return {
            "scopes": len(scopes),
            "items": sum(int(item["count"]) for item in scopes),
            "statuses": self.store.counts_by_status(),
            "top": scopes[:5],
        }

    def list_stale_candidates(
        self,
        *,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """列出当前用户可读的、疑似过期的 active 事实（配置键/版本号类）。"""
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        rows: list[dict[str, Any]] = []
        for scope_type, scope_id in scopes:
            rows.extend(
                self.store.list_scope(
                    scope_type,
                    scope_id,
                    statuses=("active",),
                    limit=RECALL_CANDIDATE_LIMIT,
                )
            )
        suspects = [row for row in rows if _looks_stale_fact(str(row.get("content") or ""))]
        suspects.sort(key=lambda row: float(row.get("updated_at") or 0), reverse=True)
        return suspects[:limit]

    def mark_stale(
        self,
        *,
        session_id: str,
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        memory_id: str = "",
    ) -> int:
        """把一条 active 记忆标为 stale（过期事实不再注入，但不删除）。返回标为 stale 的条数。"""
        if not memory_id:
            return 0
        scopes = self._scopes(platform_id, sender_id, group_id, is_group, self.cfg)
        row = self.store.get(memory_id)
        if row is None:
            return 0
        if (row["scope_type"], row["scope_id"]) not in scopes:
            return 0
        if row.get("status") == "stale":
            return 0
        self.store.set_status(memory_id, "stale")
        self.store.audit(
            memory_id=memory_id,
            scope_type=str(row["scope_type"]),
            scope_id=str(row["scope_id"]),
            action="stale",
            actor="tool",
        )
        return 1

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _scopes(
        platform_id: str,
        sender_id: str,
        group_id: str,
        is_group: bool,
        cfg: LongTermConfig,
    ) -> list[tuple[str, str]]:
        scopes: list[tuple[str, str]] = []
        if is_group and cfg.recall_include_group_scope and group_id:
            scopes.append(("group", f"{platform_id}:{group_id}"))
        if sender_id:
            scopes.append(("user", f"{platform_id}:{sender_id}"))
        return scopes

    @staticmethod
    def _candidate_scope(
        job: dict[str, Any],
        candidate_scope: str,
    ) -> tuple[str, str]:
        platform_id = str(job.get("platform_id") or "")
        if candidate_scope == "group" and job.get("group_id"):
            return "group", f"{platform_id}:{job['group_id']}"
        sender_id = str(job.get("sender_id") or "")
        if sender_id:
            return "user", f"{platform_id}:{sender_id}"
        return "", ""

    @staticmethod
    def _not_expired(row: dict[str, Any], now: float) -> bool:
        expires = row.get("expires_at")
        return expires is None or float(expires) > now

    def migrate_scope(
        self,
        source_scope_type: str,
        source_scope_id: str,
        target_scope_type: str,
        target_scope_id: str,
        *,
        platform_id: str = "shared",
        source_session: str = "",
    ) -> int:
        """把旧 scope 的 active/candidate 长期记忆复制到共享 scope（幂等去重）。"""
        if (
            not source_scope_id
            or not target_scope_id
            or (source_scope_type, source_scope_id)
            == (target_scope_type, target_scope_id)
        ):
            return 0
        try:
            rows = self.store.list_scope(
                source_scope_type,
                source_scope_id,
                statuses=("active", "candidate"),
                limit=5000,
            )
        except Exception:  # noqa: BLE001
            return 0
        inserted = 0
        now = time.time()
        for row in rows:
            kind = str(row.get("kind") or "fact")
            slot_key = str(row.get("slot_key") or "")
            content = str(row.get("content") or "")
            dedupe = _dedupe_hash(
                target_scope_type, target_scope_id, kind, slot_key, content
            )
            try:
                if self.store.get_by_hash(dedupe) is not None:
                    continue
                self.store.insert(
                    {
                        "id": str(uuid.uuid4()),
                        "scope_type": target_scope_type,
                        "scope_id": target_scope_id,
                        "platform_id": platform_id,
                        "source_session": source_session or target_scope_id,
                        "kind": kind,
                        "slot_key": row.get("slot_key"),
                        "content": content,
                        "importance": float(row.get("importance") or 0.5),
                        "confidence": float(row.get("confidence") or 0.6),
                        "status": str(row.get("status") or "active"),
                        "source": str(row.get("source") or "auto"),
                        "dedupe_hash": dedupe,
                        "evidence_count": int(row.get("evidence_count") or 1),
                        "use_count": int(row.get("use_count") or 0),
                        "created_at": float(row.get("created_at") or now),
                        "updated_at": float(row.get("updated_at") or now),
                        "last_used_at": row.get("last_used_at"),
                        "expires_at": row.get("expires_at"),
                    }
                )
                inserted += 1
            except Exception:  # noqa: BLE001
                continue
        return inserted


__all__ = ["LongTermConfig", "LongTermMemory", "LongTermStore", "estimate_tokens"]
