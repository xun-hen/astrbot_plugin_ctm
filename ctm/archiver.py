"""异步归档：本轮结束后才发生的写操作（单 worker 串行）。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from ..config import Config
from .enums import TopicAction
from .memory_store import MemoryStore
from .perception import non_conversational_reason
from .relationship import RelationshipManager
from .shared.session_groups import canonical_session
from .store import Store

MAX_QUEUE = 256
MAX_RETRIES = 2
BACKOFF_BASE = 0.5

#: turn_logs 只保留最近这么多秒（默认 30 天），更早的决策日志由归档 worker 周期性清理。
TURN_LOGS_RETENTION_SECONDS = 30 * 86400
#: 距上次清理至少这么久才再清一次；上次清理时间持久化在 plugin_meta，重载不归零。
TURN_LOGS_PURGE_INTERVAL_SECONDS = 24 * 3600
#: 单块对话最多这么多字；超过就分块摘要再合并（避免超长话题丢早期细节）。
SUMMARY_CHUNK_CHARS = 3000

_ASSERTION_TEMPLATES = (
    ("我喜欢", 0.85),
    ("我不喜欢", 0.85),
    ("我爱吃", 0.85),
    ("我住在", 0.9),
    ("我是", 0.8),
    ("我叫", 0.95),
    ("我养了", 0.85),
)


@dataclass(frozen=True)
class ArchiveJob:
    """一轮归档任务（只含数据，不含事件对象）。"""

    turn_id: str
    session_id: str
    user_text: str
    response_text: str
    topic_action: str
    persona_mode: str
    emotional_salience: float
    sticky_hit: bool
    occurred_at: float
    old_topic_id: int | None = None
    decision_json: str = ""
    injected_tokens: int = 0
    dropped_json: str = ""
    #: 切分点之前该话题的整段对话（"用户：… / 助手：…"），供摘要使用。
    topic_transcript: str = ""


class Archiver:
    """单 worker 异步归档器。"""

    def __init__(
        self,
        store: Store,
        memory: MemoryStore,
        relationship: RelationshipManager,
        cfg: Config,
        *,
        summarizer: Any = None,
        on_summary: Any = None,
    ) -> None:
        """初始化。

        Args:
            on_summary: 生成并写回话题摘要后的回调 `(topic_id)`，供自检统计。
        """
        self._store = store
        self._memory = memory
        self._relationship = relationship
        self._cfg = cfg
        self._summarizer = summarizer
        self._on_summary = on_summary
        self._queue: asyncio.Queue[ArchiveJob] = asyncio.Queue(maxsize=MAX_QUEUE)
        self._worker: asyncio.Task[None] | None = None
        self._closing = False

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """启动 worker（幂等）。"""
        if self._worker is None or self._worker.done():
            self._closing = False
            self._worker = asyncio.create_task(self._run())

    async def stop(self, timeout: float = 5.0) -> None:
        """停止 worker 并 flush 队列。"""
        self._closing = True
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    def queue_size(self) -> int:
        """当前归档队列长度（供命令/页面健康检查读取）。"""
        return self._queue.qsize()

    async def enqueue(self, job: ArchiveJob) -> bool:
        """入队（非阻塞）；队列满或已关闭返回 False。"""
        if self._closing:
            return False
        try:
            self._queue.put_nowait(job)
            return True
        except asyncio.QueueFull:
            return False

    async def archive_async(self, job: ArchiveJob) -> None:
        """外部入口（同步语义的兼容名）。"""
        await self.enqueue(job)

    # ------------------------------------------------------------------ worker
    async def _run(self) -> None:
        """worker 主循环；worker 自身永不退出。"""
        while True:
            job = await self._queue.get()
            try:
                await self._archive_one(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._queue.task_done()

    async def _archive_one(self, job: ArchiveJob) -> None:
        """执行一轮归档流水线（阶段失败互不影响）。"""
        await self._with_retry("summarize", job, lambda: self._summarize_topic(job))
        await self._with_retry("assert", job, lambda: self._extract_assertions(job))
        await self._with_retry("episode", job, lambda: self._detect_episode(job))
        await self._with_retry(
            "relationship", job, lambda: self._update_relationship(job)
        )
        await self._with_retry("log", job, lambda: self._log_turn(job))

    async def _with_retry(self, stage: str, job: ArchiveJob, fn: Any) -> Any:
        """带指数退避的重试包装；最终失败落 archive_failures。"""
        for attempt in range(MAX_RETRIES + 1):
            try:
                return await fn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt >= MAX_RETRIES:
                    try:
                        self._store.insert_archive_failure(
                            turn_id=job.turn_id,
                            stage=stage,
                            error=str(exc),
                            payload=job.decision_json,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    return None
                await asyncio.sleep(BACKOFF_BASE * (2**attempt))
        return None

    # ------------------------------------------------------------------ stages
    async def _summarize_topic(self, job: ArchiveJob) -> str | None:
        """为被切分（软切/硬切）的旧话题生成摘要并写回。

        v0.5.0 之前只有软切会调用到这里，且只喂"标题 + 最后一句前 120 字"；
        现在两个入口都会调用，输入改为切分点之前该话题的**整段对话**。
        """
        if not job.old_topic_id:
            return None
        topic_id = int(job.old_topic_id)
        topic = self._store.get_topic(topic_id)
        if not topic:
            return None
        title = str(topic.get("title") or "")
        transcript = (job.topic_transcript or "").strip()
        if not transcript:
            transcript = f"用户：{job.user_text[:500]}" if job.user_text else ""
        summary = self._fallback_summary(title, transcript)
        if self._summarizer is not None and transcript:
            generated = await self._generate_summary(title, transcript, job.session_id)
            if generated:
                summary = generated
        self._store.update_topic(topic_id, summary=summary)
        if self._on_summary is not None:
            try:
                self._on_summary(topic_id)
            except Exception:  # noqa: BLE001
                pass
        # 标题若仍是"消息截断"（如 `cat /etc/resolv …`）或命令文本，用摘要回填一个
        # 可读标题（问题 10）。
        backfilled = _backfill_title(title, summary)
        if backfilled and backfilled != title:
            self._store.update_topic(topic_id, title=backfilled)
        self._memory.save_summary(
            canonical_session(job.session_id, self._cfg.memory.shared_sessions),
            topic_id,
            summary,
            job.turn_id,
            importance=0.8,
        )
        return summary

    async def _generate_summary(self, title: str, transcript: str, session_id: str) -> str:
        """生成摘要；超长对话先分块摘要、再合并（避免早期细节丢失）。"""
        chunks = _split_chunks(transcript)
        if len(chunks) <= 1:
            generated = await self._call_summarizer(
                build_summary_prompt(title, transcript), session_id
            )
            return generated.strip()[:1200] if len(generated.strip()) >= 40 else ""
        partials: list[str] = []
        for index, chunk in enumerate(chunks, start=1):
            part = await self._call_summarizer(
                build_summary_prompt(f"{title}（片段 {index}/{len(chunks)}）", chunk),
                session_id,
            )
            if len(part.strip()) >= 20:
                partials.append(part.strip())
        if not partials:
            return ""
        if len(partials) == 1:
            return partials[0][:1200]
        merged = await self._call_summarizer(
            build_merge_prompt(title, partials), session_id
        )
        if len(merged.strip()) >= 40:
            return merged.strip()[:1200]
        return "\n".join(partials)[:1200]

    async def _call_summarizer(self, prompt: str, session_id: str = "") -> str:
        """调用摘要回调，兼容只接受一个参数的旧签名；失败返回空串。"""
        if self._summarizer is None:
            return ""
        try:
            try:
                result = await self._summarizer(prompt, session_id)
            except TypeError:
                # 兼容只接受一个参数的旧回调
                result = await self._summarizer(prompt)  # type: ignore[misc]
        except Exception:  # noqa: BLE001 - 摘要失败由调用方回退规则摘要
            return ""
        return str(result or "")

    @staticmethod
    def _fallback_summary(title: str, transcript: str) -> str:
        """无模型/模型失败时的确定性摘要：保留可检索的具体信息。"""
        lines = [line.strip() for line in transcript.splitlines() if line.strip()]
        user_lines = [line for line in lines if line.startswith("用户：")]
        assistant_lines = [line for line in lines if line.startswith("助手：")]
        tail = " / ".join(line[2:].strip() for line in user_lines[-3:])[:300]
        said = (assistant_lines[-1][3:].strip() if assistant_lines else "")[:200]
        parts = [f"【{title or '未命名话题'}】"]
        if user_lines:
            parts.append(f"在解决什么：{tail or '未记录'}")
        if said:
            parts.append(f"已确认的结论与参数：{said}")
        parts.append("未完成事项：无" if len(user_lines) < 2 else "未完成事项：详见上下文")
        parts.append("踩过的坑：无")
        parts.append(f"（共 {len(user_lines)} 轮对话）")
        return "\n".join(parts)

    async def _extract_assertions(self, job: ArchiveJob) -> list[dict[str, Any]]:
        """规则抽取用户断言。"""
        results: list[dict[str, Any]] = []
        text = job.user_text or ""
        for template, base_confidence in _ASSERTION_TEMPLATES:
            index = text.find(template)
            if index < 0:
                continue
            value = text[index + len(template) :].strip(" 。！？,.!?")
            if not value:
                continue
            confidence = min(1.0, base_confidence)
            if confidence < self._cfg.memory.assertion_confidence_threshold:
                continue
            content = f"用户{template}{value}"
            self._memory.save_assertion(
                canonical_session(job.session_id, self._cfg.memory.shared_sessions),
                content,
                confidence,
                [value[:8]],
                job.turn_id,
            )
            results.append(
                {
                    "content": content,
                    "confidence": confidence,
                    "keywords": [value[:8]],
                }
            )
        return results

    async def _detect_episode(self, job: ArchiveJob) -> dict[str, Any] | None:
        """判定是否形成情节记忆。"""
        salience = abs(job.emotional_salience)
        if salience == 0.0:
            # 无情绪信号时即使粘性命中（如「你答应我的」）也不写「情绪 +0.00」的
            # 噪音情节：一条 `emotional_salience=0.6` 却没有真实情绪的 episode 会污染
            # 记忆库（问题 6）。
            return None
        if salience < self._cfg.memory.episode_salience_threshold and not job.sticky_hit:
            return None
        content = f"用户提到：{job.user_text[:80]}（情绪 {job.emotional_salience:+.2f}）"
        self._memory.save_episode(
            canonical_session(job.session_id, self._cfg.memory.shared_sessions),
            content,
            max(salience, 0.6),
            [],
            job.turn_id,
        )
        return {"content": content, "salience": max(salience, 0.6), "keywords": []}

    async def _update_relationship(self, job: ArchiveJob) -> None:
        """更新关系状态。"""
        if not self._cfg.relationship.enabled:
            return
        signal = SimpleNamespace(
            session_id=job.session_id,
            text=job.user_text,
            emotion_score=job.emotional_salience,
        )
        intent = None
        try:
            payload = json.loads(job.decision_json or "{}")
        except (ValueError, TypeError):
            payload = {}
        if (
            isinstance(payload, dict)
            and payload.get("turn_source") != "proactive_followup"
            and getattr(self._cfg.intent, "enabled", False)
            and getattr(self._cfg.intent, "relation_nudge", True)
        ):
            intent = payload.get("intent") if isinstance(payload, dict) else None
        self._relationship.update_after_turn(
            signal, None, job.response_text, intent=intent
        )

    async def _log_turn(self, job: ArchiveJob) -> None:
        """写 turn_logs；按时间间隔清理过期决策日志（问题 7：否则无限增长）。

        上次清理时间持久化在 `plugin_meta`，插件 reload 后不会归零（问题 3 的教训）。
        """
        self._store.insert_turn_log(
            turn_id=job.turn_id,
            session_id=job.session_id,
            decision_json=job.decision_json or "{}",
            injected_tokens=job.injected_tokens,
            dropped_json=job.dropped_json or None,
        )
        now = time.time()
        last_purge = float(self._store.get_meta("turn_logs_last_purge_at", 0.0) or 0.0)
        if now - last_purge >= TURN_LOGS_PURGE_INTERVAL_SECONDS:
            try:
                self._store.purge_turn_logs(now - TURN_LOGS_RETENTION_SECONDS)
                self._store.set_meta("turn_logs_last_purge_at", now)
            except Exception:  # noqa: BLE001 - 清理失败不影响主流程
                pass

def build_summary_prompt(title: str, transcript: str) -> str:
    """把话题标题 + 整段对话拼成摘要 prompt（模块级，便于单测）。"""
    header = f"话题标题：{title or '（未命名）'}\n"
    body = (
        "对话片段（按时间顺序，用户/助手交替）：\n"
        + transcript
        + "\n\n请按系统提示的四段结构输出摘要。"
    )
    return header + body


def build_merge_prompt(title: str, partials: list[str]) -> str:
    """把多段分块摘要拼成"合并成四段式"的 prompt（模块级，便于单测）。"""
    header = f"话题标题：{title or '（未命名）'}\n"
    body = (
        "以下是同一段长对话按时间顺序分块生成的摘要片段，请合并成**一段**四段式摘要"
        "（在解决什么 / 已确认的结论与参数 / 未完成事项 / 踩过的坑），"
        "保留所有具体信息（文件名、配置项、数字、版本号），不要重复、不要编造。\n\n"
        + "\n\n".join(
            f"【片段 {index}】\n{text}" for index, text in enumerate(partials, start=1)
        )
        + "\n\n只输出合并后的摘要正文。"
    )
    return header + body


def _split_chunks(text: str, size: int = SUMMARY_CHUNK_CHARS) -> list[str]:
    """把长文本按固定长度切块（供分块摘要）。"""
    value = text or ""
    if not value:
        return []
    if len(value) <= size:
        return [value]
    return [value[index : index + size] for index in range(0, len(value), size)]


def _clip_title(text: str, limit: int = 24) -> str:
    """把标题收敛到 limit 字以内，优先在标点处收尾，避免把词切断。"""
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    head = value[:limit]
    for separator in ("，", "。", "、", "；", "：", "！", "？", ",", ".", ";", "!", "?"):
        index = head.rfind(separator)
        if index >= limit // 2:  # 至少保留一半内容再收尾
            return head[:index].rstrip()
    return head


def _needs_title_backfill(title: str) -> bool:
    """判断标题是否需要回填：空、占位、或消息截断（以 … 结尾）。"""
    value = (title or "").strip()
    if not value:
        return True
    if value in ("新话题", "未命名话题", "（临时话题）", "...", "new"):
        return True
    if re.fullmatch(r"图片\s*×?\s*\d*", value):
        return True
    return value.endswith("…") or value.endswith("...")


def _title_from_summary(summary: str) -> str:
    """从摘要里提取可读标题候选：优先「在解决什么」小节正文首句。

    真实摘要带 Markdown（`**在解决什么**\\n…` 或 `**在解决什么**：…`），必须先剥
    修饰再取正文，否则会把 `在解决什么**` 当标题（数据污染）。返回的标题
    **不以 `…` 结尾**，否则下一次归档又判定「需要回填」而每轮反复重写。
    """
    text = (summary or "").strip()
    if not text:
        return ""
    # 逐行剥掉行首 Markdown 修饰（`**` / `#` / 反引号 / `>` / `-`）。
    lines = [
        re.sub(r"^\s*[*#`>\-]+\s*", "", line).strip()
        for line in text.splitlines()
    ]
    heading_index = -1
    for index, line in enumerate(lines):
        if "在解决什么" in line:
            heading_index = index
            break
    first = ""
    if heading_index >= 0:
        after = lines[heading_index].split("在解决什么", 1)[1].strip(" 　*#：:：-")
        if after:
            first = after
        else:
            # 小节名独占一行：向后找第一条非空正文。
            for line in lines[heading_index + 1 :]:
                if line:
                    first = line
                    break
    if not first:
        first = next((line for line in lines if line), "")
    first = first.strip(" 　*#：:：-").rstrip("…。. ").strip()
    if len(first) < 4 or first in ("在解决什么", "已确认的结论与参数"):
        return ""
    return _clip_title(first)


def _backfill_title(title: str, summary: str) -> str:
    """标题需要回填时，用摘要生成新标题；候选不干净时宁可放弃也不写脏。"""
    if not _needs_title_backfill(title):
        return title
    candidate = _title_from_summary(summary)
    if not candidate and re.fullmatch(r"图片\s*×?\s*\d*", (title or "").strip()):
        # 纯图话题没有摘要可提：给一个稳定的可读标题，别停在 `[图片×3]` 上。
        return "图片消息"
    # 护栏：候选里仍残留 Markdown 星号/反引号，或太短，就放弃回填（宁可不改）。
    if not candidate or re.search(r"[*#`]", candidate):
        return title
    return candidate


_DIRTY_STORED_TITLE_RE = re.compile(
    r"^(?:<system_|\[system_|judge_sim_|https?\s|[#$]\s*/)", re.I
)


def sanitize_topic_titles(store: Any, limit: int = 1000) -> int:
    """把历史脏话题标题（注入块/代码/URL/内部枚举/命令）改成「未命名对话」。

    幂等；只改名，不归档、不删数据，避免破坏仍活跃的对话上下文。
    """
    updated = 0
    for row in store.list_all_topics(limit):
        title = str(row.get("title") or "").strip()
        if not title or title in {"未命名对话", "新话题", "图片消息"}:
            continue
        if non_conversational_reason(title) or _DIRTY_STORED_TITLE_RE.match(title):
            try:
                store.update_topic(int(row["id"]), title="未命名对话")
            except Exception:  # noqa: BLE001
                continue
            updated += 1
    return updated


def backfill_dirty_titles(store: Any, limit: int = 500) -> int:
    """一次性回填历史脏标题（归档早于 v0.6.1 回填修复、不再走归档路径的话题）。

    Args:
        store: `ctm.store.Store` 实例（提供 `list_topics_needing_title_backfill`）。
        limit: 单次最多处理行数。

    Returns:
        实际修改的条数；幂等（已是干净标题不会重复改）。
    """
    updated = 0
    for row in store.list_topics_needing_title_backfill(limit):
        title = str(row.get("title") or "")
        summary = str(row.get("summary") or "")
        new_title = _backfill_title(title, summary)
        if not new_title or new_title == title:
            continue
        try:
            store.update_topic(int(row["id"]), title=new_title)
        except Exception:  # noqa: BLE001 - 单行失败不影响其余
            continue
        updated += 1
    return updated
