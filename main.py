"""AstrBot 接线层：消息入口 → 联合决策 → 单次注入 → 异步归档。

**接线约定（v0.4.1 起，硬约束）**：所有 `@filter.*` handler 必须是
`CtmPlugin` 的**类方法**（第一参数 `self`）。AstrBot 装载插件时会把插件实例
`functools.partial` 绑到 handler 的第一个位置参数上
（`astrbot/core/star/star_manager.py`，4.26/4.28/4.29 一致）；模块级
`async def f(event)` 会被派发成 `f(实例, event)` → `TypeError`，而该异常被
`context_utils.call_handler` 吞掉只留一行框架 ERROR 日志，然后照常走 LLM。
外部表现：加载成功、启动日志正常、配置生效，但一条消息都不处理、库 0 行、
插件日志 0 行（v0.4.0 的现场）。启动自检见 `ctm/bindings.py`。

所有 hook 都吞掉异常（CancelledError 除外），插件出错不能变成"用户消息没人回"。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import random
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.api.star import Context, Star
from astrbot.core.agent.message import TextPart

from .config import PLUGIN_NAME, Config, load_config
from .ctm import bindings, capabilities, modes, registry
from .ctm import character as character_mod
from .ctm import expression as expression_mod
from .ctm.evl import ExpressionContext, ExpressionPipeline
from .ctm.intent import render as render_intent
from .ctm.intent import IntentJudge
from .ctm.intent import analyze as analyze_intent
from .ctm.intent import fuse as fuse_intent
from .ctm.intent import parse_intent
from .ctm.intent.persona_router import PersonaRouter
from .ctm.auth import AuthService
from .ctm.overrides import JudgeOverride
from .ctm.adaptive import AdaptiveConfig, AdaptiveDebounce
from .ctm.aggregation import Aggregator
from .ctm.archiver import ArchiveJob, Archiver
from .ctm.bounded import bounded_add, bounded_put
from .ctm.cognition import Cognition, TurnDecision
from .ctm.commands import CtmCommands
from .ctm.core.memory_caller import MEMORY_DIAG_EXTRA, MemoryCaller
from .ctm.core.persona_caller import PERSONA_DIAG_EXTRA, PersonaCaller
from .ctm.enums import TopicAction
from .ctm.core.injection import InjectionBuilder
from .ctm.longterm.manager import LongTermMemory
from .ctm.longterm.store import LongTermStore
from .ctm.memory_store import MemoryStore
from .ctm.observability import Diag, LogCode, configure, log_event
from .ctm.perception import (
    NON_CONVERSATIONAL_SKIP,
    Perception,
    component_types,
    with_media_placeholder,
)
from .ctm.proactive import ProactiveManager, in_quiet_hours
from .ctm.relationship import RelationshipManager
from .ctm.runtime import default_active_plugin_slot
from .ctm.store import Store
from .ctm.topic_judge import TopicJudge
from .ctm.topic_state import TOPIC_STACK_LIMIT, TopicStateMachine

MESSAGE_PRIORITY = 1000
DECISION_EXTRA = "ctm_decision"
#: 本轮长期记忆注入的统计，随下一轮 decision_json 落库（召回可观测）。
LT_RECALL_EXTRA = "ctm_lt_recall"
#: 本轮角色状态快照（M1），由 `_decision_payload` 合并进 decision_json。
CHARACTER_EXTRA = "ctm_character"
#: 本轮表达意图（M3），通过 event extra 暴露给宿主插件。
EXPRESSION_EXTRA = "ctm_expression"

#: 当前活跃实例。**只给页面 API 用**（重载后路由还指着旧对象，会看到陈旧状态）。
#: 注意：handler 仍然是类方法，不依赖这个指针（v0.4.0 的坑）。
_ACTIVE_PLUGIN: "CtmPlugin | None" = None
#: R8-B：槽位是主存储；`_ACTIVE_PLUGIN` 仅作为外部兼容镜像同步更新。
_ACTIVE_PLUGIN_SLOT = default_active_plugin_slot


def active_plugin() -> "CtmPlugin | None":
    """返回当前活跃实例；供页面路由在每次请求时解析。"""
    return _ACTIVE_PLUGIN_SLOT.get()


def _set_active_plugin(plugin: "CtmPlugin | None") -> None:
    """唯一写入入口：同步槽位与兼容镜像（保持“最后构造者生效”语义）。"""
    global _ACTIVE_PLUGIN
    _ACTIVE_PLUGIN_SLOT.activate(plugin)
    _ACTIVE_PLUGIN = plugin


def _clear_active_plugin(plugin: "CtmPlugin") -> None:
    """唯一清理入口：仅当当前活跃实例就是它时才清空，避免旧实例误清新实例。"""
    global _ACTIVE_PLUGIN
    _ACTIVE_PLUGIN_SLOT.deactivate(plugin)
    _ACTIVE_PLUGIN = _ACTIVE_PLUGIN_SLOT.get()
#: 归档摘要用的会话轮次窗口（太长的旧话题只保留最近这些轮，避免摘要 prompt 爆掉）
TRANSCRIPT_MAX_TURNS = 60
TRANSCRIPT_MAX_CHARS = 12000
#: 话题摘要的固定要求：保留可复用的具体信息，而不是形容词。
SUMMARY_SYSTEM_PROMPT = """你是对话归档员。把给定的对话片段压缩成一段日后能检索、能复用的摘要。

要求：
1. 四段结构，用中文小标题：在解决什么 / 已确认的结论与参数 / 未完成事项 / 踩过的坑；
2. **优先保留具体信息**：文件名、配置项名、命令、数字、版本号、报错关键词；
3. 200–400 字，不要客套话，不要编造片段里没有的内容；
4. 某段没有内容就写「无」。

只输出摘要正文，不要解释你在做什么。"""
#: 主动消息的可选润色：只改语气，不许新增事实（ROADMAP §6.4）。
PROACTIVE_POLISH_PROMPT = """你是陪伴型助手。把给定的一句主动问候改写得自然、口语化、有温度，
保留原有事实与意图，不要新增任何信息，不要提问以外的新话题，只输出这一句话（不超过 40 字）。"""

#: 主动意图送达后可选发一条 QQ 空间；只发安全的日常内容，不泄露私聊。
PROACTIVE_QZONE_PROMPT = """你是角色本人，突然有点心血来潮，想在 QQ 空间发一条简短的日常说说。
只写 25–80 字中文正文，自然、口语、有一点生活感；可以体现此刻的心情或状态。
不要提及聊天记录、具体用户、私事、承诺、健康诊断或任何隐私；不要提问、不要 Markdown、
不要引号、不要链接、不要 emoji 堆砌。只输出说说正文，不要解释。"""

PROACTIVE_QZONE_REPLY_PROMPT = """你是角色本人，正在 QQ 空间回复别人在你说说下的评论。
只写一条 10–60 字的中文回复，自然、口语、有温度；不要泄露私聊/隐私，不编造事实，
不要@对方、不要 Markdown、不要引号、不要解释。只输出回复正文。"""


class CtmPlugin(Star):
    """与你的记忆相伴插件主体（原「对话认知中枢」）。"""

    def __init__(self, context: Context, config: dict | None = None) -> None:
        """初始化（只装配，不连接数据库）。

        Args:
            context: AstrBot 上下文。
            config: 插件配置（通常是 `AstrBotConfig`，dict 子类）。
        """
        super().__init__(context)
        _set_active_plugin(self)
        self.cfg: Config = load_config(config)
        self.diag = Diag()
        self.data_dir = Path(self._data_dir())
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # 先绑好日志出口：即使 initialize() 提前返回（配置未启用等），
        # 入口日志也一定能打出来——"零日志"本身不能成为故障的一部分。
        configure(self._emit_log)

        self.store = Store(self._resolve_db_path())
        # M4 一次性判定纠正：读写 plugin_meta，take() 原子消费。
        self.judge_override = JudgeOverride(self.store)
        # 登录页：本地账户注册/登录（服务端 SQLite，跨设备可用）。
        self.auth_service = AuthService(self.store)
        self.perception = Perception(self.cfg.topic)
        # M6：最近一条消息反映出的平台能力（页面/接口诊断用，不参与平台分支）。
        self.last_capabilities: capabilities.PlatformCapabilities | None = None
        self.topic_sm = TopicStateMachine(self.store, self.cfg.topic)
        self.memory = MemoryStore(self.store, self.cfg.memory)
        #: core 访问 memory 的唯一入口（short/long recall、write、revoke）。
        self.memory_caller = MemoryCaller(self)
        self.persona_caller = PersonaCaller(self)
        self.relationship = RelationshipManager(self.store, self.cfg.relationship)
        self.evl = ExpressionPipeline(self.cfg.evl)
        #: 当前会话临时关闭 EVL（`/ctm expression off`）。
        self._evl_disabled: set[str] = set()
        self.builder = InjectionBuilder(self.cfg)
        self.cognition = Cognition(self.cfg, self.builder, self.topic_sm)
        self.commands = CtmCommands(self)
        self.archiver = Archiver(
            self.store,
            self.memory,
            self.relationship,
            self.cfg,
            summarizer=self._summarize_with_model,
            on_summary=self._on_summary_generated,
        )
        self.lt: LongTermMemory | None = None
        self._lt_store: LongTermStore | None = None
        self._started = False
        self._pending_old_topic: dict[str, int | None] = {}
        self._pending_emotion: dict[str, float] = {}
        self._pending_sticky: dict[str, bool] = {}
        self._recent: dict[str, deque[str]] = {}
        self._last_assistant: dict[str, str] = {}
        self._topic_disabled: set[str] = set()
        self._fallback_reason = "not_tried"
        self._handler_binding: dict[str, str] = {}
        self._plugin_set_state = "unknown"
        self._started_at = 0.0
        self._turn_buffer: dict[str, deque[tuple[str, str]]] = {}
        # 自适应防抖：按 (会话, 用户) 的发消息节奏调窗口；与聚合器共用同一时钟。
        self.adaptive = AdaptiveDebounce(
            AdaptiveConfig(
                enabled=self.cfg.topic.aggregation_adaptive_enabled,
                min_seconds=self.cfg.topic.aggregation_adaptive_min_seconds,
                max_seconds=self.cfg.topic.aggregation_adaptive_max_seconds,
                base_seconds=self.cfg.topic.aggregation_debounce_seconds,
            ),
            clock=time.monotonic,
        )
        self.aggregation = Aggregator(
            enabled=self.cfg.topic.aggregation_enabled,
            debounce_seconds=self.cfg.topic.aggregation_debounce_seconds,
            max_wait_seconds=self.cfg.topic.aggregation_max_wait_seconds,
            media_window_seconds=self.cfg.topic.aggregation_media_window_seconds,
            media_max_wait_seconds=(
                self.cfg.topic.aggregation_media_max_wait_seconds
            ),
            clock=time.monotonic,
            on_anomaly=self._agg_anomaly,
            on_merge=self._on_aggregation_merged,
            adaptive=self.adaptive
            if self.cfg.topic.aggregation_enabled
            and self.cfg.topic.aggregation_adaptive_enabled
            else None,
        )
        self.topic_judge: TopicJudge | None = None
        if self.cfg.topic.judge_enabled:
            self.topic_judge = TopicJudge(
                provider_getter=self._get_judge_provider,
                provider_id=self.cfg.topic.judge_provider_id,
                timeout_seconds=self.cfg.topic.judge_timeout_seconds,
                max_checks_per_hour=self.cfg.topic.judge_max_checks_per_hour,
                history_turns=self.cfg.topic.judge_history_turns,
                include_assistant_reply=self.cfg.topic.judge_include_assistant_reply,
                always_llm=self.cfg.topic.judge_always_llm,
                sim_continue=self.cfg.topic.judge_sim_continue,
                sim_new_topic=self.cfg.topic.judge_sim_new_topic,
                time_gap_minutes=self.cfg.topic.judge_time_gap_minutes,
                min_message_length=self.cfg.topic.judge_min_message_length,
                short_message_length=self.cfg.topic.judge_short_message_length,
                min_new_confidence=self.cfg.topic.judge_min_confidence,
            )
        self.intent_judge: IntentJudge | None = None
        if self.cfg.intent.enabled and self.cfg.intent.model_mode != "off":
            self.intent_judge = IntentJudge(
                provider_getter=self._get_intent_provider,
                provider_id=self.cfg.intent.provider_id,
                timeout_seconds=self.cfg.intent.timeout_seconds,
            )
        self.persona_router = PersonaRouter(
            getattr(self.cfg.intent, "min_residence_turns", 2)
        )
        # M2 主动行为：实例在 initialize() 里才装配（需要长期记忆 store）。
        self._proactive: ProactiveManager | None = None
        self._proactive_task: asyncio.Task | None = None
        self._qzone_task: asyncio.Task | None = None
        self._qzone_reply_task: asyncio.Task | None = None
        self._last_proactive_summary: dict[str, Any] = {}
        logger.info(f"[{PLUGIN_NAME}] 实例已构造 | 数据目录={self.data_dir}")

    # ------------------------------------------------------------------ handler 接线
    # 必须是类方法（见模块 docstring）：框架会把实例 partial 到第一参数上。
    @filter.event_message_type(filter.EventMessageType.ALL, priority=MESSAGE_PRIORITY)
    async def ctm_on_event(self, event: AstrMessageEvent) -> None:
        """消息入口：感知、决策、挂决策；不阻断事件。"""
        try:
            await self.on_message(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[{PLUGIN_NAME}] 消息入口异常（已兜住）：{exc}")

    @filter.on_llm_request()
    async def ctm_on_llm_request(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """LLM 请求前：唯一注入点。"""
        try:
            await self.on_llm_request(event, req)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[{PLUGIN_NAME}] 注入阶段异常（已兜住）：{exc}")

    @filter.on_llm_response()
    async def ctm_on_llm_response(
        self, event: AstrMessageEvent, response: LLMResponse
    ) -> None:
        """LLM 响应后：投递归档任务。"""
        try:
            await self.on_llm_response(event, response)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[{PLUGIN_NAME}] 归档投递异常（已兜住）：{exc}")

    @filter.on_decorating_result()
    async def ctm_on_decorating_result(self, event: AstrMessageEvent) -> None:
        """发送前：把长回复拆成短段逐条发送（可关闭）。"""
        try:
            await self.on_decorating_result(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception(f"[{PLUGIN_NAME}] 分段发送异常（已兜住）：{exc}")

    @filter.command("ctm")
    async def ctm_command(self, event: AstrMessageEvent):
        """`/ctm` 管理命令入口。"""
        async for result in self.on_command(event):
            yield result

    @filter.command("topicweave", alias={"话题织机"})
    async def ctw_command(self, event: AstrMessageEvent):
        """`/topicweave` 别名入口（与 `/ctm` 等价）。"""
        async for result in self.on_command(event):
            yield result

    def _verify_plugin_set(self) -> str:
        """自检：本插件是否在 AstrBot 全局 `plugin_set` 白名单里。

        `plugin_set` 是**全局白名单**（`["*"]` 表示全部启用，空列表表示全不启用）。
        不在名单里的插件，handler 会在 `waking_check` 阶段被直接丢弃（只有 DEBUG
        日志），表现与"插件没装"完全一样：零日志、零数据、回复正常。这是真机上
        除 handler 绑定之外的第二个静默门禁。

        Returns:
            `ok` / `not_listed` / `empty` / `unknown`。
        """
        try:
            getter = getattr(self.context, "get_config", None)
            raw = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001 - 自检不能影响插件运行
            return "unknown"
        if not isinstance(raw, dict):
            return "unknown"
        plugin_set = raw.get("plugin_set")
        if not isinstance(plugin_set, list):
            return "unknown"
        if "*" in plugin_set:
            return "ok"
        if not plugin_set:
            return "empty"
        return "ok" if PLUGIN_NAME in plugin_set else "not_listed"

    def _verify_handler_binding(self) -> dict[str, str]:
        """启动自检：handler 是否都已注册并被框架绑定到本实例。

        这一类故障（见模块 docstring）在运行期完全静默，只能在启动时核对。
        自检失败只记 WARN，不阻断插件。

        Returns:
            `{handler 名: ok|missing|unbound|unknown}`。
        """
        try:
            from astrbot.core.star.star_handler import star_handlers_registry
        except Exception:  # noqa: BLE001 - 老版本/无框架时跳过
            return dict.fromkeys(bindings.HANDLER_NAMES, bindings.STATUS_UNKNOWN)
        result = bindings.audit_handlers(
            star_handlers_registry,
            type(self).__module__,
            bindings.HANDLER_NAMES,
        )
        bad = {
            name: status
            for name, status in result.items()
            if status != bindings.STATUS_OK
        }
        if bad:
            log_event(
                LogCode.HANDLER_BINDING,
                error=",".join(f"{name}={status}" for name, status in bad.items()),
            )
            logger.warning(
                f"[{PLUGIN_NAME}] handler 绑定自检异常：{bad}。"
                "handler 必须是本插件的类方法（第一参数 self），"
                "否则 AstrBot 派发时会 TypeError 且被框架吞掉（表现为零日志、零数据）。"
            )
        else:
            logger.info(
                f"[{PLUGIN_NAME}] handler 绑定自检通过："
                f"{len(result)} 个 handler 均已绑定本实例。"
            )
        return result


    # ------------------------------------------------------------------ 生命周期
    async def initialize(self) -> None:
        """插件加载：自检 handler 绑定、建库、起归档 worker、起长期记忆 worker。"""
        configure(self._emit_log)
        self._started_at = time.time()
        self._handler_binding = self._verify_handler_binding()
        self._plugin_set_state = self._verify_plugin_set()
        if self._plugin_set_state in ("not_listed", "empty"):
            logger.warning(
                f"[{PLUGIN_NAME}] 本插件不在 AstrBot 全局 plugin_set 白名单里"
                f"（当前状态 {self._plugin_set_state}）。白名单是全局开关，"
                "不在名单内的插件 handler 会在消息派发阶段被静默丢弃："
                "表现为零日志、零数据、回复正常。"
                f"修复：WebUI → 配置 → 插件 → 把 {PLUGIN_NAME} 加入 plugin_set"
                "（或把 plugin_set 设为 [\"*\"]）。"
            )
            log_event(
                LogCode.PLUGIN_SET,
                reason=self._plugin_set_state,
            )
        if not self.cfg.enabled:
            logger.warning(
                f"[{PLUGIN_NAME}] 配置 basic.enabled=false，插件不工作"
                "（面板 → 插件配置 → 启用认知中枢）。这条 WARN 是故意留的："
                "关掉总开关时不能只剩静默。"
            )
            return
        try:
            await asyncio.to_thread(self.store.init)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[{PLUGIN_NAME}] 数据库初始化失败：{exc}")
            return
        try:
            await asyncio.to_thread(self._backfill_dirty_titles)
        except Exception as exc:  # noqa: BLE001 - 回填失败不能拖垮启动
            logger.warning(f"[{PLUGIN_NAME}] 历史脏标题回填失败：{exc}")
        try:
            migrated = await asyncio.to_thread(self.store.migrate_popped_topics)
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能拖垮启动
            logger.warning(f"[{PLUGIN_NAME}] popped 话题迁移失败：{exc}")
        else:
            if migrated:
                logger.info(
                    f"[{PLUGIN_NAME}] 已把 {migrated} 条 popped 话题迁回 archived"
                    "（v0.8.0-preview.1/.2 回溯弹栈留下的孤儿状态）"
                )
        if (
            self.cfg.topic.aggregation_enabled
            and self.cfg.topic.aggregation_debounce_seconds < 3.0
        ):
            logger.warning(
                f"[{PLUGIN_NAME}] 聚合基础窗口只有 "
                f"{self.cfg.topic.aggregation_debounce_seconds}s：真机上大部分连发间隔"
                " > 5s，窗口太小会让连发各开一轮。建议面板里调到 5–6s"
                "（含媒体的轮次会自动用 media_window，不受这里影响）。"
            )
        try:
            cleaned = await asyncio.to_thread(self.store.cleanup_command_topics)
        except Exception as exc:  # noqa: BLE001 - 清理失败不能拖垮启动
            logger.warning(f"[{PLUGIN_NAME}] 指令残句话题清理失败：{exc}")
        else:
            if cleaned:
                logger.info(
                    f"[{PLUGIN_NAME}] 已归档 {cleaned} 条指令残句话题（ctm/doctor 之类）"
                )
        try:
            pruned = await asyncio.to_thread(
                self.store.prune_topic_stacks, TOPIC_STACK_LIMIT
            )
        except Exception as exc:  # noqa: BLE001 - 裁剪失败不能拖垮启动
            logger.warning(f"[{PLUGIN_NAME}] 话题栈裁剪失败：{exc}")
        else:
            if pruned:
                logger.info(
                    f"[{PLUGIN_NAME}] 已把话题栈裁到最近 {TOPIC_STACK_LIMIT} 层"
                    f"（删除 {pruned} 行）"
                )
        try:
            self.archiver.start()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 归档 worker 启动失败：{exc}")
        if self.cfg.longterm.enabled:
            try:
                self._lt_store = LongTermStore(self._resolve_db_path())
                await asyncio.to_thread(self._lt_store.init)
                self.lt = LongTermMemory(
                    self._lt_store,
                    self.cfg.longterm,
                    self._get_provider,
                    revision_getter=self.store.session_revision,
                )
                await self.lt.start()
                promoted = self.lt.promote_candidate_events()
                if promoted:
                    logger.info(
                        f"[{PLUGIN_NAME}] 已转正 {promoted} 条事件记忆（candidate→active）"
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{PLUGIN_NAME}] 长期记忆初始化失败：{exc}")
                self.lt = None
        try:
            from .ctm.shared.session_migration import migrate_shared_sessions

            shared_stats = await asyncio.to_thread(
                migrate_shared_sessions,
                self.store,
                self.lt,
                self.cfg.memory.shared_sessions,
            )
            if shared_stats.get("short") or shared_stats.get("long"):
                logger.info(
                    f"[{PLUGIN_NAME}] 共享记忆迁移：短期 {shared_stats.get('short', 0)} 条，"
                    f"长期 {shared_stats.get('long', 0)} 条"
                )
        except Exception as exc:  # noqa: BLE001 - 迁移失败不能拖垮启动
            logger.warning(f"[{PLUGIN_NAME}] 共享记忆迁移失败：{exc}")
        self._started = True
        if self.cfg.proactive.enabled:
            self._start_proactive()
        if self.cfg.proactive.enabled and self.cfg.proactive.qzone_enabled:
            self._start_qzone_loop()
        if (
            self.cfg.proactive.enabled
            and self.cfg.proactive.qzone_enabled
            and self.cfg.proactive.qzone_reply_enabled
        ):
            self._start_qzone_reply_loop()
        try:
            from .ctm.web_api import register_page_api

            register_page_api(self.context, self, provider=active_plugin)
        except Exception as exc:  # noqa: BLE001 - 页面不可用不能拖垮插件
            logger.warning(f"[{PLUGIN_NAME}] 页面后端注册失败：{exc}")
        logger.info(
            f"[{PLUGIN_NAME}] 已启动 | db={self._resolve_db_path()} | "
            f"longterm={'on' if self.lt else 'off'}"
        )

    async def terminate(self) -> None:
        """插件卸载：flush 归档、checkpoint、关连接。

        每一步都**限时**：卸载卡住会把 AstrBot 的插件管理锁一起占死，
        之后所有 reload / 禁用 / 热更新都会一直超时（真机上踩过：
        归档或长期记忆 worker 卡在 provider 请求里，`await worker` 永不返回）。
        """
        _clear_active_plugin(self)
        self._started = False
        try:
            self.aggregation.close()
        except Exception:  # noqa: BLE001
            pass
        if self._proactive_task is not None:
            self._proactive_task.cancel()
            with contextlib.suppress(
                asyncio.CancelledError, asyncio.TimeoutError, Exception
            ):
                await asyncio.wait_for(self._proactive_task, 3.0)
            self._proactive_task = None
        if self._qzone_task is not None:
            self._qzone_task.cancel()
            with contextlib.suppress(
                asyncio.CancelledError, asyncio.TimeoutError, Exception
            ):
                await asyncio.wait_for(self._qzone_task, 3.0)
            self._qzone_task = None
        if self._qzone_reply_task is not None:
            self._qzone_reply_task.cancel()
            with contextlib.suppress(
                asyncio.CancelledError, asyncio.TimeoutError, Exception
            ):
                await asyncio.wait_for(self._qzone_reply_task, 3.0)
            self._qzone_reply_task = None
        await self._await_bounded("archiver.stop", self.archiver.stop(3.0), 6.0)
        if self.lt is not None:
            await self._await_bounded("longterm.close", self.lt.close(), 3.0)
        if self._lt_store is not None:
            self._sync_bounded("lt_store.close", self._lt_store.close)
        self._sync_bounded("store.close", self._close_store)
        logger.info(f"[{PLUGIN_NAME}] 已卸载。")

    @staticmethod
    async def _await_bounded(label: str, coro: Any, timeout: float) -> None:
        """等待一个协程，超时即放弃（卸载绝不能被单步拖死）。"""
        try:
            await asyncio.wait_for(coro, timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(f"[{PLUGIN_NAME}] 卸载步骤 {label} 超时 {timeout}s，已放弃等待。")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 卸载步骤 {label} 失败：{exc}")

    @staticmethod
    def _sync_bounded(label: str, fn: Any) -> None:
        """执行同步清理，异常只记日志。"""
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 卸载步骤 {label} 失败：{exc}")

    def _close_store(self) -> None:
        """checkpoint + 关闭 SQLite（幂等）。"""
        self.store.checkpoint()
        self.store.close()

    def _backfill_dirty_titles(self) -> int:
        """一次性回填历史脏标题（归档早于标题回填修复的话题）。幂等、便宜。"""
        from .ctm.archiver import backfill_dirty_titles, sanitize_topic_titles

        updated = backfill_dirty_titles(self.store)
        if updated:
            logger.info(f"[{PLUGIN_NAME}] 已回填 {updated} 条历史脏标题")
        sanitized = sanitize_topic_titles(self.store)
        if sanitized:
            logger.info(f"[{PLUGIN_NAME}] 已净化 {sanitized} 条非对话话题标题")
        return updated

    def _intent_rule(self, text: str) -> Any:
        """规则层意图；关闭/异常返回 None。"""
        cfg = getattr(self.cfg, "intent", None)
        if cfg is None or not cfg.enabled or not cfg.rules_enabled:
            return None
        try:
            return analyze_intent(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 意图规则失败：{exc}")
            return None

    async def _intent_model(
        self,
        text: str,
        *,
        session_id: str,
        recent: list[str] | None,
        last_assistant: str,
    ) -> Any:
        """模型层意图；关闭/异常返回 None。"""
        cfg = getattr(self.cfg, "intent", None)
        if (
            cfg is None
            or not cfg.enabled
            or cfg.model_mode == "off"
            or self.intent_judge is None
            or not session_id
        ):
            return None
        try:
            return await self.intent_judge.judge(
                session_id=session_id,
                message=text,
                recent=recent,
                last_assistant=last_assistant,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 意图模型失败，回退规则：{exc}")
            return None

    def _intent_payload(self, rule: Any, model: Any) -> dict[str, Any] | None:
        """融合规则/模型并做置信度门槛；返回可序列化 dict 或 None。"""
        cfg = getattr(self.cfg, "intent", None)
        if cfg is None or not cfg.enabled:
            return None
        if rule is not None and rule.confidence >= 0.85:
            fused = rule
        else:
            fused = fuse_intent(rule, model)
        if fused is None:
            return None
        if cfg.confidence_threshold and fused.confidence < cfg.confidence_threshold:
            return None
        try:
            return fused.to_dict()
        except Exception:  # noqa: BLE001
            return None

    async def _intent_for(
        self,
        text: str,
        *,
        session_id: str = "",
        recent: list[str] | None = None,
        last_assistant: str = "",
    ) -> dict[str, Any] | None:
        """规则优先；规则未命中/低置信时并行模型，再融合；失败返回 None。"""
        rule = self._intent_rule(text)
        if rule is not None and rule.confidence >= 0.85:
            return self._intent_payload(rule, None)
        model = await self._intent_model(
            text,
            session_id=session_id,
            recent=recent,
            last_assistant=last_assistant,
        )
        return self._intent_payload(rule, model)

    def _apply_persona_route(
        self, session_id: str, decision: Any, intent_payload: Any
    ) -> Any:
        """P3：意图驱动人格路由（带最小驻留；可影子模式）。"""
        cfg = getattr(self.cfg, "intent", None)
        if (
            cfg is None
            or not cfg.enabled
            or not getattr(cfg, "persona_router", True)
            or not getattr(decision, "intent", None)
        ):
            return decision
        try:
            route = self.persona_router.route(
                session_id,
                decision.persona_mode,
                decision.intent,
                shadow=bool(getattr(cfg, "persona_shadow", False)),
            )
            if route.suggested is not None:
                logger.debug(
                    "[%s] persona route: %s -> %s (%s)%s",
                    PLUGIN_NAME,
                    decision.persona_mode.value,
                    route.mode.value,
                    route.reason,
                    " [shadow]" if getattr(cfg, "persona_shadow", False) else "",
                )
            if route.mode != decision.persona_mode:
                return replace(decision, persona_mode=route.mode)
        except Exception as exc:  # noqa: BLE001 - 路由失败不影响回复
            logger.warning(f"[{PLUGIN_NAME}] 人格路由失败：{exc}")
        return decision

    # ------------------------------------------------------------------ 消息入口
    async def _prepare_turn_judgement(
        self,
        signal: Any,
        state: Any,
        session_id: str,
        recent_list: list[str],
        last_assistant: str,
    ) -> tuple[Any, bool, bool, Any, bool, Any]:
        """R4：启动并行意图任务并等待话题判定（保持原调用顺序）。"""
        verdict = None
        intent_cfg = getattr(self.cfg, "intent", None)
        intent_enabled = bool(intent_cfg and intent_cfg.enabled)
        merged_mode = bool(
            intent_enabled
            and intent_cfg.model_mode == "merged"
            and self.topic_judge is not None
        )
        rule_result = self._intent_rule(signal.text) if intent_enabled else None
        high_rule = bool(
            rule_result is not None and rule_result.confidence >= 0.85
        )
        with_intent = bool(merged_mode and not high_rule)
        intent_task = None
        if intent_enabled and not merged_mode:
            intent_task = asyncio.create_task(
                self._intent_for(
                    signal.text,
                    session_id=session_id,
                    recent=recent_list,
                    last_assistant=last_assistant,
                )
            )
        if self.topic_judge is not None:
            try:
                verdict = await self.topic_judge.judge(
                    session_id=session_id,
                    message=signal.text,
                    state=state,
                    recent=recent_list,
                    last_assistant=last_assistant,
                    with_intent=with_intent,
                )
            except Exception:  # noqa: BLE001
                verdict = None
        return (
            verdict,
            intent_enabled,
            merged_mode,
            rule_result,
            high_rule,
            intent_task,
        )

    async def _resolve_turn_intent(
        self,
        signal: Any,
        session_id: str,
        recent_list: list[str],
        last_assistant: str,
        intent_enabled: bool,
        merged_mode: bool,
        rule_result: Any,
        high_rule: bool,
        intent_task: Any,
        verdict: Any,
    ) -> dict[str, Any] | None:
        """R4：取并行意图结果，或合并模式回退单独模型并融合。"""
        intent_payload = None
        if intent_task is not None:
            try:
                intent_payload = await intent_task
            except Exception:  # noqa: BLE001
                intent_payload = None
        elif intent_enabled and merged_mode:
            model_result = None
            if not high_rule:
                raw_intent = (
                    getattr(verdict, "intent_data", None)
                    if verdict is not None
                    else None
                )
                if isinstance(raw_intent, dict):
                    model_result = parse_intent(json.dumps(raw_intent))
                if model_result is None:
                    model_result = await self._intent_model(
                        signal.text,
                        session_id=session_id,
                        recent=recent_list,
                        last_assistant=last_assistant,
                    )
            intent_payload = self._intent_payload(rule_result, model_result)
        return intent_payload

    async def on_message(self, event: AstrMessageEvent) -> None:
        """处理一条消息：感知 → 召回 → 决策 → 挂到事件上。

        入口先打一条 `INFO_ENTRY`（含会话、文本长度、模式），每个静默返回点再打
        `DEBUG_SKIP`（带 reason）。这样"消息进来没 / 卡在哪一步"永远可查——
        v0.4.0 的故障就是因为四个返回点都不留痕、只能靠查库才发现。
        """
        session_key = str(getattr(event, "unified_msg_origin", "") or "")
        self.diag.entries += 1
        self.diag.last_entry_at = time.time()
        log_event(
            LogCode.ENTRY,
            session_id=session_key,
            text_len=len(str(getattr(event, "message_str", "") or "")),
            mode=self.cfg.topic.mode,
            enabled=self.cfg.enabled,
            aggregate=self.cfg.topic.aggregation_enabled,
        )
        if not self.cfg.enabled:
            self._skip("disabled", session_id=session_key)
            return
        if self.cfg.topic.mode == "off" or session_key in self._topic_disabled:
            self._skip(
                "mode_off" if self.cfg.topic.mode == "off" else "session_off",
                session_id=session_key,
                mode=self.cfg.topic.mode,
            )
            return
        signal = self.perception.extract(event)
        try:
            self.last_capabilities = capabilities.detect(event)
        except Exception:  # noqa: BLE001 - 能力探测失败不影响主链路
            self.last_capabilities = None
        if signal.is_command:
            self._skip("command", session_id=signal.session_id)
            await self.aggregation.accept(
                event,
                key=(signal.session_id, signal.user_id),
                text=signal.text,
                is_command=True,
            )
            return
        if signal.non_conversational in NON_CONVERSATIONAL_SKIP:
            self._skip(
                "non_conversational",
                session_id=signal.session_id,
                non_conversational=signal.non_conversational,
            )
            return
        if not signal.text and not signal.media_count:
            self._skip(
                "empty_text",
                session_id=signal.session_id,
                has_message_str=hasattr(event, "message_str"),
                message_str_type=type(
                    getattr(event, "message_str", None)
                ).__name__,
                has_message_obj=hasattr(event, "message_obj"),
                media_count=signal.media_count,
                component_types=component_types(event),
            )
            return
        if self.cfg.topic.aggregation_enabled:
            proceed = await self.aggregation.accept(
                event,
                key=(signal.session_id, signal.user_id),
                text=signal.text,
            )
            if not proceed:
                self.diag.aggregation_followers += 1
                self._skip(
                    "aggregating_follower",
                    session_id=signal.session_id,
                )
                log_event(
                    LogCode.AGGREGATION_MERGED,
                    session_id=signal.session_id,
                    merged=self.diag.aggregation_followers,
                )
                return
            # owner 恢复后事件正文已合并，重新感知一次。
            signal = self.perception.extract(event)
            if signal.non_conversational in NON_CONVERSATIONAL_SKIP:
                self._skip(
                    "non_conversational",
                    session_id=signal.session_id,
                    reason=signal.non_conversational,
                )
                return
            if not signal.text and not signal.media_count:
                self._skip(
                    "empty_after_aggregate",
                    session_id=signal.session_id,
                    media_count=signal.media_count,
                    component_types=component_types(event),
                )
                return
        # 纯图/纯文件消息没有文本：补占位文本，让话题判定、标题、摘要都拿得到输入。
        signal = with_media_placeholder(event, signal)
        session_id = signal.session_id
        turn_source = "user_turn"
        scheduled_turn = False
        if self.cfg.persona.enabled:
            try:
                if self._consume_proactive_followup(session_id):
                    turn_source = "proactive_followup"
                    scheduled_turn = True
            except Exception:  # noqa: BLE001
                pass
        recent = self._recent.get(session_id)
        if recent is None:
            recent = deque(maxlen=max(1, self.cfg.topic.judge_history_turns) + 1)
        bounded_put(self._recent, session_id, recent)
        recent_list = list(recent)
        recent.append(signal.text)
        state = self.topic_sm.load(session_id)
        self.store.ensure_session(session_id, signal.user_id)
        if not state.stack:
            state = self._ensure_initial_topic(signal, state)
        # 回溯：用户明显在说更早的话题 → 弹栈恢复（DESIGN GAP-2 A 方案）。
        backtrack_old = self._maybe_backtrack(signal, state, session_id)
        if backtrack_old is not None:
            state = self.topic_sm.load(session_id)
        relationship = self.relationship.load(session_id)
        short_recall = await self.memory_caller.recall_short(signal, state)
        candidates = short_recall.items
        self.memory_caller.record_diag(event, "short", short_recall.response)
        if short_recall.response.degraded:
            log_event(
                LogCode.RECALL,
                session_id=session_id,
                degraded=True,
                reason=short_recall.response.degraded_reason,
                strategy=short_recall.response.degraded_strategy,
            )
        old_topic = state.focus()
        (
            verdict,
            intent_enabled,
            merged_mode,
            rule_result,
            high_rule,
            intent_task,
        ) = await self._prepare_turn_judgement(
            signal,
            state,
            session_id,
            recent_list,
            self._last_assistant.get(session_id, ""),
        )
        debug = self.cfg.topic.debug_mode
        switched = False
        # M4 一次性判定纠正：take() 原子消费，只影响本轮；auto 不会跳过冷却。
        overridden_action: TopicAction | None = None
        try:
            forced = self.judge_override.take(session_id)
        except Exception as exc:  # noqa: BLE001 - 覆盖失败不影响主链路
            forced = None
            log_event(LogCode.OVERRIDE, session_id=session_id, error=str(exc))
        if forced:
            try:
                overridden_action = TopicAction(str(forced))
            except ValueError:
                overridden_action = None
            if overridden_action is not None:
                log_event(
                    LogCode.OVERRIDE,
                    session_id=session_id,
                    action=overridden_action.value,
                )
        intent_payload = await self._resolve_turn_intent(
            signal,
            session_id,
            recent_list,
            self._last_assistant.get(session_id, ""),
            intent_enabled,
            merged_mode,
            rule_result,
            high_rule,
            intent_task,
            verdict,
        )
        try:
            decision = self.cognition.decide(
                signal,
                state,
                candidates,
                relationship,
                verdict=verdict,
                forced_action=overridden_action,
                intent=intent_payload,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, session_id=session_id, error=str(exc))
            return
        if overridden_action is None and modes.should_auto_switch(
            self.cfg.topic.mode,
            verdict,
            self.cfg.topic.auto_threshold,
            debug,
        ):
            await self._auto_new_conversation(event, signal, state)
            switched = True
            state = self.topic_sm.load(session_id)
            decision = self.cognition.decide(
                signal,
                state,
                [],
                relationship,
                forced_action=TopicAction.CONTINUE,
                intent=intent_payload,
            )
        decision = self._apply_persona_route(
            session_id, decision, intent_payload
        )
        try:
            diag_now = event.get_extra(MEMORY_DIAG_EXTRA) or short_recall.diag()
        except Exception:  # noqa: BLE001
            diag_now = short_recall.diag()
        short_tokens = sum(
            max(1, len(str(getattr(item, "content", "") or "")) // 4)
            for item in decision.recall_items
        )
        # 短期召回先按候选内容计消耗；装箱后只有保留项真正注入，回写真实值。
        if isinstance(diag_now, dict):
            diag_now = dict(diag_now)
            channels = dict(diag_now.get("channels") or {})
            short_diag = dict(channels.get("short") or {})
            short_diag["consumed_tokens"] = short_tokens
            short_diag["consumed_items"] = len(decision.recall_items)
            channels["short"] = short_diag
            diag_now["channels"] = channels
            diag_now["consumed_tokens"] = sum(
                int(item.get("consumed_tokens") or 0)
                for item in channels.values()
                if isinstance(item, dict)
            )
            try:
                event.set_extra(MEMORY_DIAG_EXTRA, diag_now)
            except Exception:  # noqa: BLE001
                pass
        decision = replace(
            decision,
            memory_consumed_tokens=short_tokens,
            memory_diag=diag_now if isinstance(diag_now, dict) else None,
            turn_source=turn_source,
            scheduled_turn=scheduled_turn,
        )
        if self.cfg.persona.enabled:
            await self._observe_persona(event, signal, session_id, decision, turn_source)
            decision = replace(
                decision,
                persona_diag=event.get_extra(PERSONA_DIAG_EXTRA),
            )
        decision = await self._finalize_turn(
            event,
            signal,
            session_id,
            state,
            decision,
            old_topic,
            switched,
            backtrack_old,
        )
        self._record_turn_metrics(decision, signal, session_id, switched)

    async def _finalize_turn(
        self,
        event: AstrMessageEvent,
        signal: Any,
        session_id: str,
        state: Any,
        decision: TurnDecision,
        old_topic: Any,
        switched: bool,
        backtrack_old: int | None,
    ) -> TurnDecision:
        """R4：落话题/情绪/角色/表达状态并挂载 decision 事件 extra。"""
        # 软切与硬切都要归档旧话题：之前硬切把 old_topic_id 置空，导致
        # `auto` 模式是细节丢失最严重的一条路（见诊断报告 3.2）。
        archive_old_topic = None
        if old_topic is not None and (
            switched
            or decision.topic_action
            in (TopicAction.SOFT_BOUNDARY, TopicAction.HARD_SWITCH)
        ):
            archive_old_topic = old_topic.topic_id
        if modes.should_persist_state(self.cfg.topic.mode, self.cfg.topic.debug_mode):
            self._apply_topic_action(signal, state, decision, force_hard=False)
            # 若本轮是回溯弹栈，被弹下的话题也要留摘要（否则内容全丢）。
            self._pending_old_topic[session_id] = (
                archive_old_topic if archive_old_topic is not None else backtrack_old
            )
        else:
            self._pending_old_topic[session_id] = None
        self._pending_emotion[session_id] = signal.emotion_score
        self._pending_sticky[session_id] = signal.sticky_hit
        if self.cfg.character.enabled:
            try:
                await self._apply_character(event, signal, decision, session_id)
            except Exception as exc:  # noqa: BLE001 - 角色状态失败不影响回复
                log_event(
                    LogCode.STORE_ERROR,
                    session_id=session_id,
                    error=f"character:{exc}",
                )
        try:
            decision = await self._apply_expression(event, decision, session_id)
        except Exception as exc:  # noqa: BLE001 - 表达意图失败不影响回复
            log_event(
                LogCode.EXPRESSION,
                session_id=session_id,
                error=str(exc),
            )
        event.set_extra(DECISION_EXTRA, decision)
        return decision

    def _record_turn_metrics(
        self,
        decision: TurnDecision,
        signal: Any,
        session_id: str,
        switched: bool,
    ) -> None:
        """R4：累计决策诊断计数并输出召回/决策日志。"""
        self.diag.turns += 1
        self.diag.decisions += 1
        # 功能闭环：证明这些能力"真的产出过"，而不是只有接线（自检的可选闭环项用）。
        if signal.media_count:
            self.diag.mark("media")
        self.diag.mark("decision")
        if decision.recall_items:
            self.diag.mark("recall")
        self.diag.last_decision_at = time.time()
        self.diag.soft_switches += int(decision.topic_action == TopicAction.SOFT_BOUNDARY)
        self.diag.hard_switches += int(
            decision.topic_action == TopicAction.HARD_SWITCH or switched
        )
        self.diag.recall_items += len(decision.recall_items)
        self.diag.dropped_items += len(decision.dropped_items)
        self.diag.injected_tokens += decision.estimated_tokens
        # 短期召回可观测（2026-12-08 报告问题 3）：与长期召回共用同一套字段口径。
        if decision.recall_items or decision.dropped_items:
            log_event(
                LogCode.RECALL,
                session_id=session_id,
                turn_id=decision.turn_id,
                kept=[
                    f"{item.memory_id}:{item.memory_type.value}"
                    for item in decision.recall_items
                ],
                scores=[round(item.score, 3) for item in decision.recall_items],
                usage=[round(item.usage, 3) for item in decision.recall_items],
                dropped=len(decision.dropped_items),
                tokens=decision.estimated_tokens,
            )
        log_event(
            LogCode.DECISION,
            session_id=session_id,
            turn_id=decision.turn_id,
            action=decision.topic_action.value,
            persona=decision.persona_mode.value,
            tokens=decision.estimated_tokens,
        )

    async def on_llm_request(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """唯一注入点：常驻注入 CTM 决策块 + 长期记忆块。"""
        if not self.cfg.enabled:
            self._skip("llm_request_disabled", session_id=str(getattr(
                event, "unified_msg_origin", "") or ""))
            return
        session_id = event.unified_msg_origin
        self.diag.llm_requests += 1
        log_event(
            LogCode.LLM_REQUEST,
            session_id=session_id,
            mode=self.cfg.topic.mode,
            prompt_len=len(str(getattr(req, "prompt", "") or "")),
            has_decision=isinstance(event.get_extra(DECISION_EXTRA), TurnDecision),
        )
        inject_ctm = bool(
            modes.should_inject(self.cfg.topic.mode, self.cfg.topic.debug_mode)
        ) and session_id not in self._topic_disabled
        decision = event.get_extra(DECISION_EXTRA)
        if not isinstance(decision, TurnDecision) and inject_ctm:
            decision = await self._fallback_decision(event)
        # 单一预算（问题 11）：短期记忆用掉多少，长期记忆只能用剩下的；短期为空时
        # 长期记忆就能用满总预算，不再出现"一处空、一处满"。
        budget = self.cfg.memory.injection_budget_tokens
        used = decision.estimated_tokens if isinstance(decision, TurnDecision) else 0
        remaining = max(0, budget - used) if isinstance(decision, TurnDecision) else budget
        lt_tokens = await self._inject_longterm(event, req, max_tokens=remaining)
        if isinstance(decision, TurnDecision):
            refreshed = event.get_extra(DECISION_EXTRA)
            if isinstance(refreshed, TurnDecision):
                decision = refreshed
        remaining = max(0, int(remaining) - int(lt_tokens or 0))
        # M1 角色状态：预算优先级最低，装不下就整段丢弃（长期记忆先装）。
        if self.cfg.character.enabled and self.cfg.character.inject:
            remaining = await self._inject_character(
                event, req, session_id, remaining
            )
        if self.cfg.persona.enabled and inject_ctm:
            remaining = await self._inject_persona(
                event, req, decision, session_id, remaining
            )
            if isinstance(decision, TurnDecision):
                refreshed = event.get_extra(DECISION_EXTRA)
                if isinstance(refreshed, TurnDecision):
                    decision = refreshed
        if not inject_ctm:
            self._skip(
                "inject_off",
                session_id=session_id,
                mode=self.cfg.topic.mode,
                debug=self.cfg.topic.debug_mode,
            )
            return
        if decision is None:
            # 曾经这里有个 `if self.diag.decisions:` 门禁——计数为 0 恰恰是
            # 最需要留痕的时刻（"入口被抢占"整类故障因此完全静默）。
            self.diag.no_decision += 1
            log_event(
                LogCode.NO_DECISION,
                session_id=session_id,
                reason=self._fallback_reason,
            )
            return
        self._inject_decision(req, decision, session_id)

    async def _fallback_decision(
        self, event: AstrMessageEvent
    ) -> TurnDecision | None:
        """消息入口被抢占时的兜底判定（只注入，不改话题状态）。

        与 v0.4.0 的差别：**没有话题栈也要兜底**。栈只由 `on_message` 建立，
        而兜底本来就是给"on_message 没跑到"准备的；旧逻辑 `if not state.stack:
        return None` 会形成死锁——入口被抢占 → 栈永远为空 → 兜底永远放弃。

        返回 None 时把原因写进 `self._fallback_reason`，由调用方记日志。
        """
        self._fallback_reason = "unknown"
        if not self.cfg.topic.detect_in_hook_enabled:
            self._fallback_reason = "fallback_disabled"
            return None
        if self.topic_judge is None:
            self._fallback_reason = "judge_disabled"
            return None
        if not modes.should_inject(
            self.cfg.topic.mode, self.cfg.topic.debug_mode
        ):
            self._fallback_reason = "inject_off"
            return None
        if event.unified_msg_origin in self._topic_disabled:
            self._fallback_reason = "session_off"
            return None
        signal = self.perception.extract(event)
        if signal.non_conversational in NON_CONVERSATIONAL_SKIP:
            self._fallback_reason = f"non_conversational:{signal.non_conversational}"
            return None
        if not signal.text and not signal.media_count:
            self._fallback_reason = "empty_text"
            return None
        signal = with_media_placeholder(event, signal)
        if signal.is_command:
            self._fallback_reason = "command"
            return None
        session_id = signal.session_id
        state = self.topic_sm.load(session_id)
        if not state.stack:
            state = self._ephemeral_state(signal, state)
            self._fallback_reason = "empty_stack_recovered"
        relationship = self.relationship.load(session_id)
        recent_items = list(self._recent.get(session_id, ()))
        recent = recent_items[-max(1, self.cfg.topic.judge_history_turns) :]
        intent_task = None
        if self.cfg.intent.enabled:
            intent_task = asyncio.create_task(
                self._intent_for(
                    signal.text,
                    session_id=session_id,
                    recent=recent,
                    last_assistant=self._last_assistant.get(session_id, ""),
                )
            )
        try:
            verdict = await self.topic_judge.judge(
                session_id=session_id,
                message=signal.text,
                state=state,
                recent=recent,
                last_assistant=self._last_assistant.get(session_id, ""),
            )
            intent_payload = None
            if intent_task is not None:
                try:
                    intent_payload = await intent_task
                except Exception:  # noqa: BLE001
                    intent_payload = None
            decision = self.cognition.decide(
                signal, state, [], relationship, verdict=verdict, intent=intent_payload
            )
            decision = self._apply_persona_route(
                session_id, decision, intent_payload
            )
        except Exception as exc:  # noqa: BLE001
            self._fallback_reason = f"decide_error:{exc}"
            return None
        if self._fallback_reason == "unknown":
            self._fallback_reason = "ok"
        log_event(
            LogCode.PREEMPTED,
            session_id=session_id,
            action=decision.topic_action.value,
            reason=self._fallback_reason,
        )
        return decision

    def _ephemeral_state(self, signal: Any, state: Any) -> Any:
        """构造只存在于内存的话题状态（不写库），供空栈兜底判定使用。"""
        from .ctm.topic_state import TopicNode, TopicState

        now = time.time()
        try:
            title = self.topic_sm.title_for(getattr(signal, "text", ""))
        except Exception:  # noqa: BLE001
            title = ""
        title = (title or "").strip() or "（临时话题）"
        node = TopicNode(
            topic_id=-1,
            title=title,
            created_at=now,
            last_active_at=now,
        )
        return TopicState(
            session_id=str(getattr(state, "session_id", "") or ""),
            stack=[node],
            current_topic=title,
            previous_topic=getattr(state, "previous_topic", None),
            turns_since_switch=int(getattr(state, "turns_since_switch", 0) or 0),
            last_switch_at=float(getattr(state, "last_switch_at", 0.0) or 0.0),
            soft_boundary_pending=bool(
                getattr(state, "soft_boundary_pending", False)
            ),
        )

    def _attach_temp_part(
        self, req: ProviderRequest, text: str, session_id: str, kind: str
    ) -> bool:
        """把一段文本挂成**临时用户内容块**（不改 system_prompt、不进历史）。

        这是本插件唯一的注入方式：每轮都不动 system prompt，provider 的缓存
        前缀才能稳定命中（2026-12-03 市场审查意见）。
        """
        try:
            part = TextPart(text=text).mark_as_temp()
            parts = getattr(req, "extra_user_content_parts", None)
            if parts is None:
                parts = []
                req.extra_user_content_parts = parts
            parts.append(part)
            return True
        except Exception as exc:  # noqa: BLE001
            self.diag.injection_errors += 1
            log_event(
                LogCode.INJECTION_ERROR,
                session_id=session_id,
                error=f"{kind}:{exc}",
            )
            return False

    def _inject_decision(
        self,
        req: ProviderRequest,
        decision: TurnDecision,
        session_id: str,
    ) -> None:
        """把决策渲染成 Prompt 块并追加（唯一渲染点）。"""
        try:
            built = self.builder.build(decision)
            payload = self.builder.cap_by_ratio(
                built,
                req.system_prompt or "",
                self.cfg.injection.max_prompt_growth_ratio,
            )
            # 意图段放在裁剪之后追加：它很短（≤150 字）且必须送达主 LLM，
            # 不能被基于原 Prompt 比例的尾部裁剪吃掉。
            if (
                getattr(self.cfg, "intent", None) is not None
                and self.cfg.intent.enabled
                and self.cfg.intent.inject
                and decision.intent
            ):
                intent_text = render_intent(decision.intent)
                if intent_text:
                    payload = f"{payload}\n\n{intent_text}" if payload else intent_text
            # 冲突标记只在确实检测到冲突时追加，避免影响正常路径的长度/缓存。
            conflicts = (
                (decision.memory_diag or {}).get("conflict_flags")
                if isinstance(decision.memory_diag, dict)
                else None
            )
            if conflicts:
                lines = ["【记忆冲突标记】以下召回记忆可能互相矛盾，请结合当前对话谨慎使用："]
                for flag in conflicts[:5]:
                    if isinstance(flag, dict):
                        lines.append(f"- {flag.get('reason', '')}：{flag.get('detail', '')}")
                if len(lines) > 1:
                    note = "\n".join(lines)
                    payload = f"{payload}\n\n{note}" if payload else note
        except Exception as exc:  # noqa: BLE001
            self.diag.injection_errors += 1
            log_event(LogCode.INJECTION_ERROR, session_id=session_id, error=str(exc))
            return
        if payload != built:
            # 注入被增幅上限裁剪：这不是故障，但要让"为什么只有这么点内容"可查。
            log_event(
                LogCode.PROMPT_GROWTH_CAPPED,
                session_id=session_id,
                before_chars=len(built),
                after_chars=len(payload),
                ratio=self.cfg.injection.max_prompt_growth_ratio,
            )
        if decision.dropped_items and not decision.recall_items:
            # 预算装不下任何一条：把预算调大或降低召回条数。
            log_event(
                LogCode.BUDGET_OVERFLOW,
                session_id=session_id,
                dropped=len(decision.dropped_items),
                budget=decision.injection_budget,
            )
        if not payload.strip():
            self._skip("empty_injection", session_id=session_id)
            return
        # 市场审查要求（2026-12-03）：不要改写 system_prompt —— 每轮追加会让
        # system 前缀随轮次变化，直接破坏 provider 的 prompt 缓存命中。
        # 与长期记忆走同一条路：临时 user content part，不进历史、不改 system。
        if not self._attach_temp_part(req, payload, session_id, "decision"):
            self._skip("injection_unsupported", session_id=session_id)
            return
        self.memory.mark_recalled([item.memory_id for item in decision.recall_items])
        if decision.recall_items:
            log_event(
                LogCode.DROPPED,
                session_id=session_id,
                kept=len(decision.recall_items),
                dropped=len(decision.dropped_items),
            )

    async def on_decorating_result(self, event: AstrMessageEvent) -> None:
        """发送前钩子：按句拆成 2–3 段逐条发送，避免一次发一大段。

        只处理纯文本的 LLM 结果；平台未实现 ``event.send`` 时直接跳过，
        保留 AstrBot 默认发送路径。发送失败时尽量不重复整段。
        """
        if not self.cfg.enabled:
            return
        evl_cfg = getattr(self.cfg, "evl", None)
        if (
            evl_cfg is None
            or not evl_cfg.enabled
            or not getattr(evl_cfg, "typing_enabled", False)
        ):
            return
        session_id = str(getattr(event, "unified_msg_origin", "") or "")
        if session_id in self._evl_disabled:
            return
        try:
            result = event.get_result()
        except Exception:  # noqa: BLE001
            return
        if result is None or not getattr(result, "chain", None):
            return
        is_llm = getattr(result, "is_llm_result", None)
        if callable(is_llm) and not is_llm():
            return
        # 平台没有覆写 send 时，自己发会静默丢弃；交回默认链路。
        send_impl = getattr(type(event), "send", None)
        base_send = getattr(AstrMessageEvent, "send", None)
        if send_impl is None or send_impl is base_send:
            return
        try:
            from astrbot.api.event import MessageChain
            from astrbot.api.message_components import Plain
        except Exception:  # noqa: BLE001
            return
        try:
            chain = list(result.chain)
            if not chain or not all(isinstance(comp, Plain) for comp in chain):
                return
            text = "".join(str(getattr(comp, "text", "")) for comp in chain)
            segments = self.evl.typing.split(text)
            if len(segments) <= 1:
                return
            delay = max(0, int(getattr(evl_cfg, "typing_delay_ms", 600))) / 1000.0
            sent = 0
            for index, segment in enumerate(segments):
                if index and delay:
                    await asyncio.sleep(delay)
                try:
                    await event.send(MessageChain([Plain(segment)]))
                    sent += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        f"[{PLUGIN_NAME}] 分段发送失败（第 {index + 1} 段）：{exc}"
                    )
                    if sent == 0:
                        return
                    event.clear_result()
                    event.stop_event()
                    return
            event.clear_result()
            event.stop_event()
            logger.debug(
                f"[{PLUGIN_NAME}] 分段发送 {len(segments)} 段（session={session_id}）"
            )
        except Exception as exc:  # noqa: BLE001 - 异常交回默认链路
            logger.warning(f"[{PLUGIN_NAME}] 分段发送回退默认链路：{exc}")

    async def on_llm_response(
        self, event: AstrMessageEvent, response: LLMResponse
    ) -> None:
        """响应后投递归档；同时调度长期记忆抽取。"""
        if not self.cfg.enabled:
            return
        session_id = event.unified_msg_origin
        if self.cfg.topic.debug_mode:
            return
        decision = event.get_extra(DECISION_EXTRA)
        # EVL（当前只有分句）：在归档/长期抽取之前改写，记忆与用户所见一致。
        if (
            getattr(self.cfg, "evl", None) is not None
            and self.cfg.evl.enabled
            and session_id not in self._evl_disabled
            and str(getattr(response, "role", "assistant")) == "assistant"
            and not getattr(response, "is_chunk", False)
        ):
            try:
                raw_text = getattr(response, "completion_text", "") or ""
                if raw_text:
                    persona_mode = "daily"
                    intimacy = 0.0
                    tension = 0.0
                    if isinstance(decision, TurnDecision):
                        persona_mode = decision.persona_mode.value
                        rel = decision.relationship
                        if rel is not None:
                            intimacy = float(getattr(rel, "intimacy", 0.0) or 0.0)
                            tension = float(getattr(rel, "tension", 0.0) or 0.0)
                    ctx = ExpressionContext(
                        session_id=session_id,
                        intimacy=intimacy,
                        tension=tension,
                        personality_mode=persona_mode,
                        raw_text=raw_text,
                    )
                    new_text = self.evl.process_text(raw_text, ctx)
                    if new_text and new_text != raw_text:
                        response.completion_text = new_text
                        logger.debug(
                            "[%s] EVL fragment %d -> %d chars",
                            PLUGIN_NAME,
                            len(raw_text),
                            len(new_text),
                        )
            except Exception as exc:  # noqa: BLE001 - EVL 失败不影响回复
                logger.warning(f"[{PLUGIN_NAME}] EVL 处理失败，保留原文：{exc}")
        response_text = getattr(response, "completion_text", "") or ""
        user_text = event.message_str or ""
        bounded_put(self._last_assistant, session_id, response_text[:500])
        if isinstance(decision, TurnDecision):
            # 摘要要用"切分点之前"的整段对话，所以先取轨迹、后记本轮。
            job = ArchiveJob(
                turn_id=decision.turn_id,
                session_id=session_id,
                user_text=user_text,
                response_text=response_text,
                topic_action=decision.topic_action.value,
                persona_mode=decision.persona_mode.value,
                emotional_salience=float(
                    self._pending_emotion.pop(session_id, 0.0)
                ),
                sticky_hit=self._pending_sticky.pop(session_id, False),
                occurred_at=time.time(),
                old_topic_id=self._pending_old_topic.pop(session_id, None),
                decision_json=json.dumps(
                    self._decision_payload(decision, event), ensure_ascii=False
                ),
                injected_tokens=decision.estimated_tokens,
                dropped_json=json.dumps(decision.dropped_items, ensure_ascii=False),
                topic_transcript=self._transcript(session_id),
            )
            try:
                if not await self.archiver.enqueue(job):
                    log_event(LogCode.ARCHIVE_DROPPED, session_id=session_id)
            except Exception:  # noqa: BLE001
                pass
            event.set_extra(DECISION_EXTRA, None)
        self._remember_turn(session_id, user_text, response_text)
        self._observe_longterm(event, response_text)

    # ------------------------------------------------------------------ 归档辅助
    async def _summarize_with_model(self, prompt: str, session_id: str = "") -> str:
        """用当前会话模型生成话题摘要；失败返回空串（由归档器回退到规则摘要）。"""
        provider = await self._resolve_provider(
            session_id, self.cfg.topic.judge_provider_id
        )
        if provider is None:
            return ""
        try:
            response = await asyncio.wait_for(
                provider.text_chat(
                    system_prompt=SUMMARY_SYSTEM_PROMPT,
                    contexts=[{"role": "user", "content": prompt}],
                    request_max_retries=1,
                ),
                timeout=max(3.0, float(self.cfg.topic.judge_timeout_seconds) * 2),
            )
        except Exception as exc:  # noqa: BLE001 - 摘要失败不能影响归档其余阶段
            log_event(LogCode.STORE_ERROR, session_id=session_id, error=f"summarize:{exc}")
            return ""
        return str(getattr(response, "completion_text", "") or "").strip()

    def _remember_turn(self, session_id: str, user_text: str, assistant_text: str) -> None:
        """把一轮对话放进滚动缓冲，供切分时生成整段摘要。"""
        bucket = self._turn_buffer.get(session_id)
        if bucket is None:
            bucket = deque(maxlen=TRANSCRIPT_MAX_TURNS)
        bounded_put(self._turn_buffer, session_id, bucket)
        bucket.append((user_text or "", assistant_text or ""))

    def _transcript(self, session_id: str) -> str:
        """把当前缓冲拼成"用户/助手"交替的文本（不含本轮，调用方先取再记）。"""
        bucket = self._turn_buffer.get(session_id)
        if not bucket:
            return ""
        parts: list[str] = []
        for user_text, assistant_text in bucket:
            if user_text:
                parts.append(f"用户：{user_text}")
            if assistant_text:
                parts.append(f"助手：{assistant_text}")
        text = "\n".join(parts)
        return text[-TRANSCRIPT_MAX_CHARS:]

    # ------------------------------------------------------------------ 状态落地
    def _ensure_initial_topic(self, signal: Any, state: Any) -> Any:
        """空栈会话的初始话题（否则永远不会触发软边界）。"""
        try:
            title = self.topic_sm.title_for(getattr(signal, "text", ""))
            topic_id = self.store.create_topic(state.session_id, title)
            from .ctm.topic_state import TopicNode

            node = TopicNode(
                topic_id=topic_id,
                title=title,
                created_at=time.time(),
                last_active_at=time.time(),
            )
            state.stack.append(node)
            state.current_topic = title
            self.topic_sm.save(state)
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, session_id=state.session_id, error=str(exc))
        return state

    async def _current_persona_id(self, session_id: str) -> str | None:
        """取当前会话绑定的人格 ID（新建对话时带上，避免回落到默认人格）。"""
        try:
            conv_mgr = getattr(self.context, "conversation_manager", None)
            if conv_mgr is None:
                return None
            cid = await conv_mgr.get_curr_conversation_id(session_id)
            if not cid:
                return None
            conv = await conv_mgr.get_conversation(session_id, cid)
            return getattr(conv, "persona_id", None) or None
        except Exception:  # noqa: BLE001 - 拿不到就不带，行为与旧版一致
            return None

    async def _auto_new_conversation(
        self,
        event: AstrMessageEvent,
        signal: Any,
        state: Any,
    ) -> None:
        """mode=auto：新建对话（等价 /new），重置话题栈并建档。"""
        try:
            conv_mgr = getattr(self.context, "conversation_manager", None)
            if conv_mgr is not None:
                persona_id = await self._current_persona_id(event.unified_msg_origin)
                await conv_mgr.new_conversation(
                    event.unified_msg_origin,
                    event.get_platform_id(),
                    persona_id=persona_id,
                )
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, session_id=signal.session_id, error=str(exc))
        try:
            self._turn_buffer.pop(signal.session_id, None)
            self.topic_sm.hard_switch(signal, state)
            self.store.bump_session_revision(signal.session_id)
            self._ensure_initial_topic(signal, state)
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, session_id=signal.session_id, error=str(exc))
        if self.cfg.topic.new_conversation_notice:
            try:
                from astrbot.api.event import MessageChain
                from astrbot.api.message_components import Plain

                await event.send(MessageChain([Plain("（已开启新话题）")]))
            except Exception:  # noqa: BLE001
                pass

    async def manual_new_topic(
        self,
        event: AstrMessageEvent,
        title: str = "",
    ) -> str:
        """`/ctm topic new`：手动新建对话并重置话题。"""
        signal = self.perception.extract(event)
        try:
            conv_mgr = getattr(self.context, "conversation_manager", None)
            if conv_mgr is not None:
                persona_id = await self._current_persona_id(event.unified_msg_origin)
                await conv_mgr.new_conversation(
                    event.unified_msg_origin,
                    event.get_platform_id(),
                    persona_id=persona_id,
                )
            state = self.topic_sm.load(signal.session_id)
            previous = state.focus()
            if previous is not None:
                # 手动 /new 也要给旧话题留摘要（报告 3.2：否则细节全丢）
                self._pending_old_topic[signal.session_id] = previous.topic_id
            self._turn_buffer.pop(signal.session_id, None)
            self.topic_sm.hard_switch(signal, state)
            self.store.bump_session_revision(signal.session_id)
            new_title = (title or "").strip() or "新话题"
            topic_id = self.store.create_topic(signal.session_id, new_title)
            from .ctm.topic_state import TopicNode

            now = time.time()
            state.stack = [
                TopicNode(
                    topic_id=topic_id,
                    title=new_title,
                    created_at=now,
                    last_active_at=now,
                )
            ]
            state.current_topic = new_title
            state.soft_boundary_pending = True
            self.topic_sm.save(state)
        except Exception as exc:  # noqa: BLE001
            return f"新建话题失败：{exc}"
        return f"已开启新对话，话题：{new_title}"

    def _maybe_backtrack(self, signal: Any, state: Any, session_id: str) -> int | None:
        """用户明显在说更早的话题时弹栈恢复（返回被弹下的话题 id）。

        只在自动切换开启且栈深 ≥ 2 时生效；`backtrack_target` 会在整条栈里找
        最相似的旧话题（不是只看栈顶下一层），并自带最少轮数 / 相似度余量 /
        冷却窗口三道护栏，避免两个话题之间来回弹。
        """
        try:
            if not self.cfg.topic.auto_switch_enabled:
                return None
            if len(getattr(state, "stack", []) or []) < 2:
                return None
            target_index = self.topic_sm.backtrack_target(signal, state)
            if target_index is None:
                return None
            depth = len(state.stack) - 1 - target_index
            popped = self.topic_sm.pop_to_previous(
                signal, state, target_index=target_index
            )
            log_event(
                LogCode.DECISION,
                session_id=session_id,
                action="backtrack",
                topic=state.current_topic,
                depth=depth,
                popped=len(popped),
            )
            # 只有栈顶（刚离开的当前话题）需要本轮摘要：更深的节点在它们各自那次
            # 软切时就已归档并生成过摘要，而且 turn_logs 没有 topic_id，事后无法重建。
            return popped[-1].topic_id if popped else None
        except Exception:  # noqa: BLE001 - 回溯失败绝不影响回复
            return None

    def _apply_topic_action(
        self,
        signal: Any,
        state: Any,
        decision: TurnDecision,
        *,
        force_hard: bool = False,
    ) -> None:
        """把决策里的话题动作落到状态机上并保存。"""
        try:
            if force_hard or decision.topic_action == TopicAction.HARD_SWITCH:
                self.topic_sm.hard_switch(signal, state)
                return
            if decision.topic_action == TopicAction.SOFT_BOUNDARY:
                title = self.topic_sm.title_for(signal.text)
                self.topic_sm.soft_boundary(signal, state, title)
                return
            state.turns_since_switch += 1
            focus = state.focus()
            if focus is not None:
                focus.last_active_at = time.time()
                self.store.update_topic(
                    focus.topic_id, last_active_at=focus.last_active_at
                )
            self.topic_sm.save(state)
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, session_id=signal.session_id, error=str(exc))

    # ------------------------------------------------------------------ 长期记忆
    async def _inject_longterm(
        self, event: AstrMessageEvent, req: ProviderRequest, max_tokens: int | None = None
    ) -> int:
        """召回长期记忆并作为临时内容块注入；返回占用的 token 数。"""
        if self.lt is None:
            return 0
        query = (req.prompt or event.message_str or "").strip()
        caller = getattr(self, "memory_caller", None)
        if caller is None:
            return 0
        outcome = await caller.recall_long(event, req, max_tokens=max_tokens)
        self.memory_caller.record_diag(event, "long", outcome.response)
        detail = outcome.response.diagnostics or {}
        degraded = bool(outcome.response.degraded)
        text = outcome.text
        query_sha = hashlib.sha1(
            query.encode("utf-8", "ignore")
        ).hexdigest()[:8]
        if not text:
            try:
                log_event(
                    LogCode.LONGTERM_RECALL,
                    session_id=event.unified_msg_origin,
                    hits=int(detail.get("hits") or 0),
                    injected=0,
                    cut=int(detail.get("cut") or 0),
                    degraded=degraded,
                    reason=outcome.response.degraded_reason,
                    strategy=outcome.response.degraded_strategy,
                    query_sha=query_sha,
                )
            except Exception:  # noqa: BLE001
                pass
            self._apply_longterm_decision(
                event, 0, degraded=degraded, reason=outcome.response.degraded_reason
            )
            return 0
        tokens = max(1, len(text) // 4)
        stats = {
            "chars": len(text),
            "tokens": tokens,
            "hits": int(detail.get("hits") or 0),
            "injected": int(detail.get("injected") or 0),
            "ids": list(detail.get("ids") or []),
            "scores": list(detail.get("scores") or []),
            "usage": list(detail.get("usage") or []),
            "cut": int(detail.get("cut") or 0),
            "explored": bool(detail.get("explored")),
            "degraded": degraded,
            "degraded_reason": outcome.response.degraded_reason,
            "degraded_strategy": outcome.response.degraded_strategy,
            "conflict_flags": [
                {
                    "kind": flag.kind,
                    "reason": flag.reason,
                    "candidate_ids": list(flag.candidate_ids),
                }
                for flag in outcome.response.conflict_flags
            ],
            "consumed_tokens": tokens,
            "query_sha": query_sha,
        }
        try:
            event.set_extra(LT_RECALL_EXTRA, stats)
            self.diag.mark("lt_recall")
            self.diag.lt_recalls += 1
            self.diag.lt_chars += len(text)
            log_event(
                LogCode.LONGTERM_RECALL,
                session_id=event.unified_msg_origin,
                chars=stats["chars"],
                tokens=stats["tokens"],
                hits=stats["hits"],
                injected=stats["injected"],
                ids=stats["ids"],
                scores=stats["scores"],
                usage=stats["usage"],
                cut=stats["cut"],
                explored=stats["explored"],
                degraded=stats["degraded"],
                reason=stats["degraded_reason"],
                strategy=stats["degraded_strategy"],
                conflict_flags=stats["conflict_flags"],
                query_sha=stats["query_sha"],
            )
        except Exception:  # noqa: BLE001 - 统计失败不影响注入
            pass
        if not self._attach_temp_part(
            req, text, event.unified_msg_origin, "longterm"
        ):
            self._skip(
                "longterm_injection_unsupported",
                session_id=event.unified_msg_origin,
            )
            return 0
        self._apply_longterm_decision(
            event,
            tokens,
            degraded=degraded,
            reason=outcome.response.degraded_reason,
        )
        return tokens

    def _apply_longterm_decision(
        self,
        event: AstrMessageEvent,
        tokens: int,
        *,
        degraded: bool = False,
        reason: str = "",
    ) -> None:
        """把长期召回消耗/诊断回写 TurnDecision（预算账本只有它一本）。"""
        try:
            decision = event.get_extra(DECISION_EXTRA)
            if not isinstance(decision, TurnDecision):
                return
            diag = event.get_extra(MEMORY_DIAG_EXTRA)
            if not isinstance(diag, dict):
                diag = decision.memory_diag
            decision = replace(
                decision,
                memory_consumed_tokens=int(decision.memory_consumed_tokens or 0)
                + int(tokens or 0),
                memory_diag=diag if isinstance(diag, dict) else None,
            )
            event.set_extra(DECISION_EXTRA, decision)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 角色状态（M1）
    async def _persona_key_for(self, session_id: str) -> str:
        """`persona_key = persona_id or 'default'`（ROADMAP D2）。"""
        try:
            persona_id = await self._current_persona_id(session_id)
        except Exception:  # noqa: BLE001 - 拿不到 persona 就按 default
            persona_id = None
        return str(persona_id or "").strip() or "default"

    def _load_character_state(
        self, persona_key: str
    ) -> character_mod.CharacterState | None:
        """从库读取角色状态；缺失/异常返回 None。"""
        try:
            row = self.store.load_character(persona_key)
        except Exception:  # noqa: BLE001
            return None
        if not row:
            return None
        extra_raw = row.get("extra")
        extra: dict[str, float] = {}
        if isinstance(extra_raw, dict):
            for key, value in extra_raw.items():
                if isinstance(value, (int, float)):
                    extra[str(key)] = float(value)
        mood = float(row.get("mood", 0.55))
        health = max(0.0, min(1.0, float(extra.get("_health", 1.0))))
        return character_mod.CharacterState(
            persona_key=persona_key,
            energy=float(row.get("energy", character_mod.DEFAULT_ENERGY)),
            mood=mood,
            updated_at=float(row.get("updated_at") or 0.0),
            reasons=tuple(
                str(item) for item in (row.get("reasons") or []) if str(item)
            ),
            extra=extra,
            mood_state=character_mod.mood_state_of(mood),
            health=health,
            health_state=character_mod.health_state_of(health),
        )

    def _save_character_state(self, state: character_mod.CharacterState) -> None:
        """写回角色状态；失败只记日志（下一轮会重算）。"""
        try:
            extra = dict(state.extra)
            extra["_health"] = float(state.health)
            self.store.save_character(
                state.persona_key,
                energy=state.energy,
                mood=state.mood,
                updated_at=state.updated_at,
                reasons=state.reasons,
                extra=extra,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(LogCode.STORE_ERROR, error=f"character_save:{exc}")

    # ------------------------------------------------------------------ 人格状态层（L/M/S）
    def _consume_proactive_followup(self, session_id: str) -> bool:
        """消费主动消息标记：窗口内且只标第一条用户回复。"""
        cfg = self.cfg.persona
        try:
            marker = self.store.take_meta(f"last_proactive_sent:{session_id}")
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(marker, dict):
            return False
        try:
            sent_at = float(marker.get("sent_at") or 0.0)
        except (TypeError, ValueError):
            return False
        window = max(1, int(cfg.proactive_followup_window_minutes or 30)) * 60.0
        return bool(sent_at and time.time() - sent_at <= window)

    async def _observe_persona(
        self,
        event: AstrMessageEvent,
        signal: Any,
        session_id: str,
        decision: TurnDecision,
        turn_source: str,
    ) -> None:
        """规则抽取人格信号并更新 L 层；诊断合并进 PERSONA_DIAG_EXTRA。"""
        try:
            key = await self.persona_caller.persona_key_for(session_id)
            relationship = self.relationship.load(session_id)
            character = self._load_character_state(key)
            diag = await self.persona_caller.observe_turn(
                session_id,
                key,
                str(getattr(signal, "text", "") or ""),
                turn_id=decision.turn_id,
                turn_source=turn_source,
                intent=decision.intent,
                relationship=relationship,
                character=character,
            )
            if not isinstance(diag, dict):
                return
            try:
                existing = event.get_extra(PERSONA_DIAG_EXTRA)
            except Exception:  # noqa: BLE001
                existing = None
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged["observe"] = diag
            merged["turn_source"] = turn_source
            merged["scheduled_turn"] = bool(decision.scheduled_turn)
            event.set_extra(PERSONA_DIAG_EXTRA, merged)
            self.diag.mark("persona")
        except Exception:  # noqa: BLE001 - 人格观察失败不影响回复
            pass

    # ------------------------------------------------------------------ 夜间就寝时间（人格决策）
    async def _character_cfg_for(
        self, persona_key: str, session_id: str, now: float | None = None
    ) -> character_mod.CharacterConfig:
        """把当晚人格决策的 bedtime 合入角色时段的 sleep_start（不写回配置）。"""
        cfg = self.cfg.character
        if not self.cfg.persona.enabled:
            return cfg
        try:
            plan = await self.persona_caller.get_sleep_plan(
                persona_key, session_id, now=now
            )
        except Exception:  # noqa: BLE001
            plan = None
        if isinstance(plan, dict) and plan.get("bedtime"):
            return replace(cfg, sleep_start=str(plan["bedtime"]))
        return cfg

    async def _apply_character(
        self,
        event: AstrMessageEvent,
        signal: Any,
        decision: TurnDecision,
        session_id: str,
    ) -> None:
        """一轮结束后推进角色状态，并把快照挂到事件上供 decision_json 落库。"""
        cfg = self.cfg.character
        now = time.time()
        persona_key = await self._persona_key_for(session_id)
        cfg = await self._character_cfg_for(persona_key, session_id, now)
        state = self._load_character_state(persona_key)
        if state is None:
            state = character_mod.initial(persona_key, now, cfg)
        state = character_mod.advance(state, now, cfg)
        state = character_mod.apply_turn(state, signal, decision, cfg, now=now)
        self._save_character_state(state)
        snapshot = state.to_dict()
        snapshot["time_context"] = character_mod.time_context(now, now, cfg)
        try:
            event.set_extra(CHARACTER_EXTRA, snapshot)
        except Exception:  # noqa: BLE001
            pass
        self.diag.mark("character")
        log_event(
            LogCode.CHARACTER,
            session_id=session_id,
            persona=persona_key,
            energy=round(state.energy, 3),
            mood=round(state.mood, 3),
        )

    async def _inject_character(
        self,
        event: AstrMessageEvent,
        req: ProviderRequest,
        session_id: str,
        remaining: int,
    ) -> int:
        """注入「角色此刻」段；预算不足时整段丢弃（不报错），返回剩余预算。"""
        cfg = self.cfg.character
        now = time.time()
        persona_key = await self._persona_key_for(session_id)
        cfg = await self._character_cfg_for(persona_key, session_id, now)
        state = self._load_character_state(persona_key)
        if state is None:
            state = character_mod.initial(persona_key, now, cfg)
        state = character_mod.advance(state, now, cfg)
        text = character_mod.format_segment(
            state,
            now,
            cfg,
            last_interaction_at=self.store.session_last_active(session_id),
        )
        cost = character_mod.segment_tokens(text)
        if cost > int(remaining):
            self._skip(
                "character_budget",
                session_id=session_id,
                tokens=cost,
                remaining=int(remaining),
            )
            return int(remaining)
        if not self._attach_temp_part(req, text, session_id, "character"):
            return int(remaining)
        self._save_character_state(state)
        self.diag.mark("character_inject")
        return int(remaining) - cost

    async def _inject_persona(
        self,
        event: AstrMessageEvent,
        req: ProviderRequest,
        decision: Any,
        session_id: str,
        remaining: int,
    ) -> int:
        """注入 L/M/S 状态增量；放在裁剪后追加，走临时内容块。"""
        cfg = self.cfg.persona
        try:
            key = await self.persona_caller.persona_key_for(session_id)
            info = await self.persona_caller.native_info(session_id)
            state = self.persona_caller.load_state(key)
            relationship = self.relationship.load(session_id)
            character = self._load_character_state(key)
            budget = min(int(cfg.inject_max_tokens or 120), int(remaining))
            if budget <= 0:
                return int(remaining)
            text, tokens = self.persona_caller.render_dialogue(
                state,
                relationship=relationship,
                character=character,
                native_persona_available=bool(info.get("native_persona_available")),
                max_tokens=budget,
            )
            if tokens > int(remaining):
                self._skip("persona_budget", session_id=session_id, tokens=tokens)
                return int(remaining)
            if not self._attach_temp_part(req, text, session_id, "persona"):
                return int(remaining)
            try:
                existing = event.get_extra(PERSONA_DIAG_EXTRA)
            except Exception:  # noqa: BLE001
                existing = None
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(
                {
                    "native_persona_available": bool(info.get("native_persona_available")),
                    "native_persona_id": str(info.get("native_persona_id") or ""),
                    "render": {
                        "rendered": True,
                        "tokens": tokens,
                        "max_tokens": budget,
                    },
                    "L": {k: round(float(v), 4) for k, v in state.L.items()},
                }
            )
            event.set_extra(PERSONA_DIAG_EXTRA, merged)
            if isinstance(decision, TurnDecision):
                decision = replace(
                    decision,
                    persona_consumed_tokens=int(decision.persona_consumed_tokens or 0)
                    + int(tokens),
                    persona_diag=merged,
                )
                event.set_extra(DECISION_EXTRA, decision)
            self.diag.mark("persona_inject")
            return int(remaining) - int(tokens)
        except Exception:  # noqa: BLE001 - 人格注入失败不影响回复
            return int(remaining)

    # ------------------------------------------------------------------ 表达编排（M3）
    async def _apply_expression(
        self,
        event: AstrMessageEvent,
        decision: TurnDecision,
        session_id: str,
    ) -> TurnDecision:
        """推导本轮表达意图并挂到决策与事件上（M3）。

        `expression.enabled=false` 时原样返回：不写 extra、不调回调，
        `TurnDecision.expression` 保持 None（`to_dict()` 不出现该字段）。
        """
        if not self.cfg.expression.enabled:
            return decision
        state = None
        try:
            snapshot = event.get_extra(CHARACTER_EXTRA)
        except Exception:  # noqa: BLE001
            snapshot = None
        if isinstance(snapshot, dict):
            energy_value = snapshot.get("energy")
            mood_value = snapshot.get("mood")
            state = character_mod.CharacterState(
                persona_key=str(snapshot.get("persona_key") or "default"),
                energy=(
                    character_mod.DEFAULT_ENERGY
                    if energy_value is None
                    else float(energy_value)
                ),
                mood=0.55 if mood_value is None else float(mood_value),
                updated_at=float(snapshot.get("updated_at") or 0.0),
                reasons=tuple(
                    str(item) for item in (snapshot.get("reasons") or [])
                ),
            )
        expression = expression_mod.derive_expression(
            decision.persona_mode, state
        )
        # M5：宿主注册的表达微调器（异常已在 registry 内隔离）。
        expression = registry.apply_expression_modifiers(
            expression,
            {
                "persona_mode": getattr(decision.persona_mode, "value", decision.persona_mode),
                "character": state,
            },
        )
        decision = replace(decision, expression=expression)
        try:
            event.set_extra(EXPRESSION_EXTRA, expression)
        except Exception:  # noqa: BLE001
            pass
        self.diag.mark("expression")
        await self._dispatch_expression(expression, decision)
        return decision

    async def _dispatch_expression(
        self, expression: dict[str, Any], decision: TurnDecision
    ) -> None:
        """把表达意图交给宿主插件（`on_ctm_expression(expression, decision)`）。

        单个宿主异常只记 WARN，不影响其它宿主与主链路。
        """
        try:
            from astrbot.core.star.star import star_map
        except Exception:  # noqa: BLE001 - 老框架没有宿主钩子就跳过
            return
        for meta in list(star_map.values()):
            star = getattr(meta, "star_cls", None)
            if star is None or star is self:
                continue
            if not getattr(meta, "activated", True):
                continue
            handler = getattr(star, "on_ctm_expression", None)
            if not callable(handler):
                continue
            name = str(getattr(meta, "name", "") or "")
            try:
                result = handler(expression, decision)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                log_event(
                    LogCode.EXPRESSION,
                    session_id=decision.session_id,
                    plugin=name,
                    error=str(exc),
                )

    # ------------------------------------------------------------------ 主动行为（M2）
    def _start_proactive(self) -> None:
        """装配 M2 管理器并起后台扫描；任何失败只 WARN，不影响主插件。"""
        try:
            cfg = self.cfg.proactive
            self._proactive = ProactiveManager(
                self.store,
                self._lt_store,
                cfg,
                sender=self._send_proactive,
                host_dispatch=self._dispatch_proactive,
                persona_getter=self._persona_key_for,
                character_getter=self._character_for_gate,
                polish=self._polish_proactive,
                scene_renderer=self._proactive_scene,
                session_resolver=self._resolve_proactive_session,
                log=self._proactive_log,
            )
            self._proactive_task = asyncio.create_task(self._proactive_loop())
            logger.info(
                f"[{PLUGIN_NAME}] 主动行为已启用：来源={list(cfg.sources)}，"
                f"扫描间隔={cfg.scan_interval_minutes}min，"
                f"自发送={'on' if cfg.self_send else 'off'}"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] 主动行为启动失败：{exc}")
            self._proactive = None

    async def _proactive_loop(self) -> None:
        """后台扫描：只做只读候选 + 闸门，真正发送走注入的 sender。"""
        interval = max(60.0, self.cfg.proactive.scan_interval_minutes * 60.0)
        first_scan = True
        while self._started and self._proactive is not None:
            delay = min(interval, 15.0) if first_scan else interval
            first_scan = False
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            if not self._started or self._proactive is None:
                return
            try:
                summary = await self._proactive.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单轮失败继续下一轮
                logger.warning(f"[{PLUGIN_NAME}] 主动行为扫描失败：{exc}")
                continue
            self._last_proactive_summary = dict(summary)
            sent = int(summary.get("sent") or 0)
            acked = int(summary.get("acked") or 0)
            if sent or acked:
                self.diag.mark("proactive")
                log_event(
                    LogCode.PROACTIVE_SENT,
                    sent=sent,
                    acked=acked,
                    created=int(summary.get("created") or 0),
                )
            elif summary.get("candidates"):
                logger.info(
                    f"[{PLUGIN_NAME}] 主动扫描：候选 {summary.get('candidates')}，"
                    f"创建 {summary.get('created')}，发送 {sent}，"
                    f"跳过 {summary.get('skipped')}"
                )
            else:
                logger.debug(f"[{PLUGIN_NAME}] 主动扫描：暂无候选")

    async def _send_proactive(self, session_id: str, text: str) -> bool:
        """CTM 自发送：只回原会话（`context.send_message`）。

        2026-12-08 报告 4.1：proactive 串到别的通道时，先看这条日志里的
        `session_id` / `platform` 是不是原会话——发送目标永远只来自意图行，
        不允许回退到"首个可用通道"。
        """
        platform = session_id.split(":", 1)[0] if session_id else ""
        if not session_id or session_id.count(":") < 1 or not platform:
            log_event(
                LogCode.PROACTIVE_SEND,
                session_id=session_id or "-",
                platform=platform,
                error="invalid_session",
            )
            return False
        try:
            from astrbot.api.event import MessageChain
            from astrbot.api.message_components import Plain

            ok = bool(
                await self.context.send_message(
                    session_id, MessageChain([Plain(text)])
                )
            )
        except Exception as exc:  # noqa: BLE001
            log_event(
                LogCode.PROACTIVE_SEND,
                session_id=session_id,
                platform=platform,
                error=str(exc),
            )
            return False
        if ok:
            log_event(
                LogCode.PROACTIVE_SENT,
                session_id=session_id,
                platform=platform,
                chars=len(text),
            )
        else:
            log_event(
                LogCode.PROACTIVE_SEND,
                session_id=session_id,
                platform=platform,
                error="no_platform",
            )
        return ok

    async def _dispatch_proactive(self, intent: Any) -> bool:
        """把意图交给宿主插件（`on_ctm_proactive_intent`）；异常交给管理器降级。"""
        allowed = set(self.cfg.proactive.callback_plugins or ())
        try:
            from astrbot.core.star.star import star_map
        except Exception:  # noqa: BLE001 - 老版本/无框架时退回自发送
            return False
        for meta in list(star_map.values()):
            star = getattr(meta, "star_cls", None)
            if star is None or star is self:
                continue
            if not getattr(meta, "activated", True):
                continue
            name = str(getattr(meta, "name", "") or "")
            if allowed and name not in allowed:
                continue
            handler = getattr(star, "on_ctm_proactive_intent", None)
            if not callable(handler):
                continue
            result = handler(intent)
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return True
        return False

    def _character_for_gate(self, persona_key: str) -> Any:
        """主动行为的精力门：读不到状态按满精力处理。"""
        return self._load_character_state(persona_key)

    def _resolve_proactive_session(self, source_session: Any) -> str:
        """共享记忆的 follow_up 任务没有原平台会话时，回落到该 alias 的一个成员会话。"""
        raw = str(source_session or "")
        if not raw.startswith("shared:"):
            return raw
        alias = raw.split(":", 1)[1]
        sessions = self.cfg.memory.shared_sessions.get(alias) or []
        return str(sessions[0]) if sessions else ""

    def _qzone_pick_session(self) -> str:
        """随机说说借用一个最近真实会话的模型/人格，但不把该会话内容发出去。"""
        try:
            rows = self.store.recent_sessions(limit=50)
        except Exception:  # noqa: BLE001
            rows = []
        for row in rows:
            sid = str(row.get("session_id") or "")
            if sid and ":" in sid and not sid.startswith("shared:"):
                return sid
        return ""

    def _qzone_next_allowed(self, ts: float) -> float:
        """如果落在静音时段，顺延到静音结束后的几分钟内随机一个点。"""
        probe = float(ts)
        cfg = self.cfg.proactive
        for _ in range(24 * 12):
            if not in_quiet_hours(
                probe, cfg.quiet_hours, cfg.timezone, cfg.quiet_fuzz_minutes
            ):
                return probe
            probe += 300.0
        return probe

    def _qzone_delay_seconds(self, *, initial: bool) -> float:
        """随机间隔：首次约 0.5–1.5 倍首次延迟基准，之后在 min–max 之间均匀取。"""
        cfg = self.cfg.proactive
        if initial:
            base = max(60.0, float(cfg.qzone_first_delay_minutes) * 60.0)
            return random.uniform(base * 0.5, base * 1.5)
        lo = min(cfg.qzone_min_interval_hours, cfg.qzone_max_interval_hours) * 3600.0
        hi = max(cfg.qzone_min_interval_hours, cfg.qzone_max_interval_hours) * 3600.0
        return random.uniform(max(60.0, lo), max(60.0, hi))

    def _start_qzone_loop(self) -> None:
        if self._qzone_task is not None and not self._qzone_task.done():
            return
        try:
            self._qzone_task = asyncio.create_task(self._qzone_loop())
            logger.info(
                f"[{PLUGIN_NAME}] QQ空间随机说说已启用："
                f"首次基准={self.cfg.proactive.qzone_first_delay_minutes}min，"
                f"间隔={self.cfg.proactive.qzone_min_interval_hours}–"
                f"{self.cfg.proactive.qzone_max_interval_hours}h"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] QQ空间随机说说启动失败：{exc}")

    async def _qzone_loop(self) -> None:
        """随机时间发 QQ 空间（心血来潮）；持久化 next_post_at，reload 不重置。"""
        while self._started and self.cfg.proactive.qzone_enabled:
            try:
                now = time.time()
                due = float(self.store.get_meta("qzone:next_post_at", 0.0) or 0.0)
                if due <= 0:
                    due = now + self._qzone_delay_seconds(initial=True)
                    self.store.set_meta("qzone:next_post_at", due)
                elif due < now - 120.0:
                    # 长时间停机后的旧计划：不立刻打卡，像人一样过一会儿再发。
                    due = now + random.uniform(30.0, 180.0)
                    self.store.set_meta("qzone:next_post_at", due)
                wait = max(1.0, min(due - time.time(), 3600.0))
                await asyncio.sleep(wait)
                if not self._started or not self.cfg.proactive.qzone_enabled:
                    return
                now = time.time()
                if now < due - 0.5:
                    continue
                allowed = self._qzone_next_allowed(now)
                if allowed > now + 0.5:
                    self.store.set_meta("qzone:next_post_at", allowed)
                    continue
                from .ctm.integrations.qzone import find_qzone_plugin

                if find_qzone_plugin() is None:
                    # 插件可能晚于 CTM 加载；5 分钟后再探测，不提前消耗随机间隔。
                    self.store.set_meta("qzone:next_post_at", now + 300.0)
                    continue
                ok = await self._publish_qzone_now()
                if ok:
                    logger.info(f"[{PLUGIN_NAME}] QQ空间随机说说已发布")
                    delay = self._qzone_delay_seconds(initial=False)
                else:
                    delay = min(1800.0, max(300.0, self._qzone_delay_seconds(initial=True) * 0.5))
                next_due = self._qzone_next_allowed(time.time() + delay)
                self.store.set_meta("qzone:next_post_at", next_due)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单轮失败继续下一轮
                logger.warning(f"[{PLUGIN_NAME}] QQ空间随机说说循环异常：{exc}")
                try:
                    self.store.set_meta("qzone:next_post_at", time.time() + 300.0)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(60.0)

    async def _compose_qzone_post(self, intent: Any | None = None) -> str:
        """生成一条不泄露私聊的 QQ 空间日常说说；模型失败时回退人格模板。"""
        session_id = ""
        persona_key = "default"
        role_theme = ""
        if intent is not None:
            session_id = str(getattr(intent, "session_id", "") or "")
            persona_key = str(getattr(intent, "persona_key", "default") or "default")
            kind = str(getattr(intent, "kind", "check_in") or "check_in")
            role_theme = {
                "promise": "想起一件记挂的小事（不要写具体内容）",
                "follow_up": "惦记的事情有了新的进展（不要写具体内容）",
                "tension": "安静地缓一缓心情",
                "check_in": "记录此刻的日常",
            }.get(kind, "记录此刻的日常")
        else:
            session_id = self._qzone_pick_session()
            if session_id:
                try:
                    persona_key = str(
                        await self._persona_key_for(session_id) or "default"
                    )
                except Exception:  # noqa: BLE001
                    persona_key = "default"
            role_theme = random.choice(
                [
                    "随手记一笔此刻的日常，有一点心血来潮",
                    "忽然想起的某个平常瞬间（不要写具体人和事）",
                    "今天的一点小心情",
                    "像普通人发空间一样，记录此刻的状态",
                ]
            )
        state = self._load_character_state(persona_key)
        mood_state = str(getattr(state, "mood_state", "calm") or "calm")
        health_state = str(getattr(state, "health_state", "healthy") or "healthy")
        energy = float(getattr(state, "energy", 1.0) or 0.0)
        mood_cn = character_mod.MOOD_STATE_CN.get(mood_state, "平静")
        health_cn = character_mod.HEALTH_STATE_CN.get(health_state, "健康")
        user = (
            f"当前时间：{time.strftime('%Y-%m-%d %H:%M', time.localtime())}\n"
            f"角色状态：心情{mood_cn}，精力{energy:.2f}，健康{health_cn}\n"
            f"主题：{role_theme}\n请写这条 QQ 空间说说。"
        )
        try:
            provider = await self._resolve_provider(session_id, "")
        except Exception:  # noqa: BLE001
            provider = None
        if provider is not None and hasattr(provider, "text_chat"):
            try:
                response = await asyncio.wait_for(
                    provider.text_chat(
                        system_prompt=PROACTIVE_QZONE_PROMPT,
                        contexts=[{"role": "user", "content": user}],
                        request_max_retries=1,
                    ),
                    timeout=10.0,
                )
                text = str(getattr(response, "completion_text", "") or "").strip()
                text = text.splitlines()[0].strip().strip("“”\"'")[:160] if text else ""
                if text:
                    return text
            except Exception:  # noqa: BLE001 - 模型失败回退安全模板
                pass
        if health_state in ("sick", "weak"):
            return "今天状态一般，想把脚步放慢一点，早点休息。"
        if mood_state in ("sad", "low"):
            return "今天有点安静，先把心情放在这里，慢慢来。"
        if mood_state in ("happy", "excited"):
            return "今天心情不错，随手记一笔，愿明天也一样好。"
        if energy < 0.35:
            return "今天有点累，给自己留一点发呆的时间。"
        return "今天也在好好生活，记一笔平淡的小日常。"

    async def _publish_qzone_now(self) -> bool:
        """随机时间发布一条 QQ 空间说说（仅当 astrbot_plugin_qzone 已加载）。"""
        if not bool(getattr(self.cfg.proactive, "qzone_enabled", True)):
            return False
        try:
            from .ctm.integrations.qzone import find_qzone_plugin, publish_qzone_text

            if find_qzone_plugin() is None:
                return False
            text = await self._compose_qzone_post(None)
            if not text:
                return False
            result = await publish_qzone_text(text)
            if not result.get("ok"):
                logger.warning(
                    f"[{PLUGIN_NAME}] QQ空间随机说说发布失败：{result.get('error')}"
                )
                return False
            logger.info(
                f"[{PLUGIN_NAME}] QQ空间随机说说成功 tid={result.get('tid') or '-'}"
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] QQ空间随机说说异常：{exc}")
            return False

    def _qzone_reply_delay_seconds(self, *, initial: bool) -> float:
        cfg = self.cfg.proactive
        if initial:
            base = max(60.0, float(cfg.qzone_reply_first_delay_minutes) * 60.0)
            return random.uniform(base * 0.5, base * 1.5)
        lo = min(cfg.qzone_reply_min_interval_hours, cfg.qzone_reply_max_interval_hours) * 3600.0
        hi = max(cfg.qzone_reply_min_interval_hours, cfg.qzone_reply_max_interval_hours) * 3600.0
        return random.uniform(max(60.0, lo), max(60.0, hi))

    def _start_qzone_reply_loop(self) -> None:
        if self._qzone_reply_task is not None and not self._qzone_reply_task.done():
            return
        try:
            self._qzone_reply_task = asyncio.create_task(self._qzone_reply_loop())
            logger.info(
                f"[{PLUGIN_NAME}] QQ空间随机回复评论已启用："
                f"首次基准={self.cfg.proactive.qzone_reply_first_delay_minutes}min，"
                f"间隔={self.cfg.proactive.qzone_reply_min_interval_hours}–"
                f"{self.cfg.proactive.qzone_reply_max_interval_hours}h"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] QQ空间随机回复启动失败：{exc}")

    async def _qzone_reply_loop(self) -> None:
        """随机时间回复自己空间说说下的一级评论（不固定 cron）。"""
        while (
            self._started
            and self.cfg.proactive.qzone_enabled
            and self.cfg.proactive.qzone_reply_enabled
        ):
            try:
                now = time.time()
                due = float(self.store.get_meta("qzone:next_reply_at", 0.0) or 0.0)
                if due <= 0:
                    due = now + self._qzone_reply_delay_seconds(initial=True)
                    self.store.set_meta("qzone:next_reply_at", due)
                elif due < now - 120.0:
                    due = now + random.uniform(30.0, 180.0)
                    self.store.set_meta("qzone:next_reply_at", due)
                allowed = self._qzone_next_allowed(due)
                if allowed > due + 0.5:
                    due = allowed
                    self.store.set_meta("qzone:next_reply_at", due)
                wait = max(1.0, min(due - time.time(), 3600.0))
                await asyncio.sleep(wait)
                if not self._started or not self.cfg.proactive.qzone_reply_enabled:
                    return
                now = time.time()
                if now < due - 0.5:
                    continue
                from .ctm.integrations.qzone import find_qzone_plugin

                if find_qzone_plugin() is None:
                    self.store.set_meta("qzone:next_reply_at", now + 300.0)
                    continue
                ok = await self._reply_one_qzone_comment()
                if ok:
                    delay = self._qzone_reply_delay_seconds(initial=False)
                else:
                    delay = min(
                        1800.0,
                        max(300.0, self._qzone_reply_delay_seconds(initial=True) * 0.5),
                    )
                next_due = self._qzone_next_allowed(time.time() + delay)
                self.store.set_meta("qzone:next_reply_at", next_due)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{PLUGIN_NAME}] QQ空间随机回复循环异常：{exc}")
                try:
                    self.store.set_meta("qzone:next_reply_at", time.time() + 300.0)
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(60.0)

    def _qzone_has_bot_reply(self, post: Any, comment: Any, uin: int) -> bool:
        for c in getattr(post, "comments", None) or []:
            try:
                if int(getattr(c, "uin", 0) or 0) != int(uin):
                    continue
            except (TypeError, ValueError):
                continue
            if str(getattr(c, "parent_tid", "") or "") == str(getattr(comment, "tid", "") or "") and getattr(
                c, "parent_uin", None
            ) in (None, getattr(comment, "uin", None)):
                return True
        return False

    async def _reply_one_qzone_comment(self) -> bool:
        """找一个未回复的一级评论，生成自然回复并调用 QQ空间插件回复。"""
        try:
            from .ctm.integrations.qzone import list_qzone_own_posts, reply_qzone_comment

            found = await list_qzone_own_posts(limit=5)
            if not found.get("ok"):
                return False
            uin = int(found.get("uin") or 0)
            posts = found.get("posts") or []
            replied_raw = self.store.get_meta("qzone:replied_comments", []) or []
            replied = [str(item) for item in replied_raw] if isinstance(replied_raw, list) else []
            replied_set = set(replied)
            candidates: list[tuple[Any, Any, str]] = []
            for post in posts:
                for comment in getattr(post, "comments", None) or []:
                    if getattr(comment, "parent_tid", None) is not None:
                        continue  # 只回一级评论，楼中楼跳过
                    try:
                        if int(getattr(comment, "uin", 0) or 0) == uin:
                            continue
                    except (TypeError, ValueError):
                        continue
                    tid = getattr(comment, "tid", None)
                    if tid is None or str(tid) == "":
                        continue
                    if not str(getattr(comment, "content", "") or "").strip():
                        continue
                    ref = str(getattr(post, "reference", "") or getattr(post, "tid", "") or "")
                    key = f"{ref}:{tid}"
                    if key in replied_set:
                        continue
                    if self._qzone_has_bot_reply(post, comment, uin):
                        continue
                    candidates.append((post, comment, key))
            if not candidates:
                return False
            post, comment, key = random.choice(candidates)
            text = await self._compose_qzone_reply(post, comment)
            if not text:
                return False
            result = await reply_qzone_comment(post, comment, text)
            if not result.get("ok"):
                logger.warning(
                    f"[{PLUGIN_NAME}] QQ空间回复评论失败：{result.get('error')}"
                )
                return False
            replied.append(key)
            self.store.set_meta("qzone:replied_comments", replied[-300:])
            logger.info(f"[{PLUGIN_NAME}] QQ空间已回复评论 {key}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{PLUGIN_NAME}] QQ空间回复评论异常：{exc}")
            return False

    async def _compose_qzone_reply(self, post: Any, comment: Any) -> str:
        session_id = self._qzone_pick_session()
        try:
            comment_text = str(
                getattr(comment, "plain_content", None)
                or getattr(comment, "content", "")
                or ""
            ).strip()[:300]
        except Exception:  # noqa: BLE001
            comment_text = str(getattr(comment, "content", "") or "")[:300]
        post_text = str(getattr(post, "text", "") or "")[:400]
        nickname = str(getattr(comment, "nickname", "") or "")[:40]
        user = (
            f"你的说说：{post_text}\n"
            f"评论者昵称：{nickname}\n"
            f"评论内容：{comment_text}\n"
            "请写这条回复。"
        )
        try:
            provider = await self._resolve_provider(session_id, "")
        except Exception:  # noqa: BLE001
            provider = None
        if provider is not None and hasattr(provider, "text_chat"):
            try:
                response = await asyncio.wait_for(
                    provider.text_chat(
                        system_prompt=PROACTIVE_QZONE_REPLY_PROMPT,
                        contexts=[{"role": "user", "content": user}],
                        request_max_retries=1,
                    ),
                    timeout=10.0,
                )
                text = str(getattr(response, "completion_text", "") or "").strip()
                text = text.splitlines()[0].strip().strip("“”\"'")[:120] if text else ""
                if text:
                    return text
            except Exception:  # noqa: BLE001
                pass
        if any(token in comment_text for token in ("?", "？", "怎么", "为什么", "吗")):
            return "看到你的评论啦，我回头再慢慢回你～"
        return "谢谢你的评论，看到啦～"

    async def trigger_qzone_reply(self) -> bool:
        """供 /ctm qzone reply 手动测试：尝试回复一条未回复的一级评论。"""
        return await self._reply_one_qzone_comment()

    async def _proactive_scene(self, session_id: str, intent: Any) -> str:
        """主动消息发送前的人格场景片段；未开启时返回空串（行为不变）。"""
        cfg = self.cfg.persona
        if not cfg.enabled or not cfg.proactive_scene_render_enabled:
            return ""
        try:
            text, tokens, info = await self.persona_caller.render_scene(
                session_id, intent, max_tokens=cfg.proactive_scene_max_tokens
            )
            log_event(
                LogCode.PERSONA,
                session_id=session_id,
                scene="proactive",
                tokens=tokens,
                native_persona_available=bool(info.get("native_persona_available")),
            )
            return {
                "prompt": text,
                "style": info.get("style") or {},
            }
        except Exception:  # noqa: BLE001 - 场景渲染失败回退模板
            return ""

    async def _polish_proactive(self, session_id: str, text: str) -> str | None:
        """可选润色：用配置的模型把模板改顺，失败由管理器回退模板。"""
        provider = await self._resolve_provider(
            session_id, self.cfg.proactive.polish_provider_id
        )
        if provider is None:
            return None
        try:
            response = await asyncio.wait_for(
                provider.text_chat(
                    system_prompt=PROACTIVE_POLISH_PROMPT,
                    contexts=[{"role": "user", "content": text}],
                    request_max_retries=1,
                ),
                timeout=8.0,
            )
        except Exception:  # noqa: BLE001 - 润色失败回退模板
            return None
        return str(getattr(response, "completion_text", "") or "").strip()

    def _proactive_log(self, code: str, **fields: Any) -> None:
        """把管理器里的稳定日志码转给统一日志出口。"""
        session_id = str(fields.pop("session_id", "-"))
        try:
            log_code = LogCode(code)
        except ValueError:
            log_code = LogCode.PROACTIVE_SEND
        log_event(log_code, session_id=session_id, **fields)

    @staticmethod
    def _decision_payload(decision: TurnDecision, event: AstrMessageEvent) -> dict[str, Any]:
        """decision_json 的落库版本：带上本轮长期记忆注入统计。

        `_inject_longterm()` 在 llm_request 阶段才知道注入了什么，而 decision 在
        on_message 就生成了；这里从 event extra 里取回并合并（2026-12-02 报告 P2-2）。
        """
        payload = decision.to_dict()
        try:
            stats = event.get_extra(LT_RECALL_EXTRA)
        except Exception:  # noqa: BLE001
            stats = None
        if isinstance(stats, dict):
            payload["lt_recall"] = stats
        try:
            memory_diag = event.get_extra(MEMORY_DIAG_EXTRA)
        except Exception:  # noqa: BLE001
            memory_diag = None
        if isinstance(memory_diag, dict):
            payload["memory_diag"] = memory_diag
        try:
            persona_diag = event.get_extra(PERSONA_DIAG_EXTRA)
        except Exception:  # noqa: BLE001
            persona_diag = None
        if isinstance(persona_diag, dict):
            payload["persona_diag"] = persona_diag
        try:
            snapshot = event.get_extra(CHARACTER_EXTRA)
        except Exception:  # noqa: BLE001
            snapshot = None
        if isinstance(snapshot, dict):
            payload["character"] = snapshot
        # M4 张力时间序列（/relation）：把本轮关系快照一起落库，
        # 历史行没有该字段时页面按空点处理。
        relationship = decision.relationship
        if relationship is not None:
            payload["relationship"] = {
                "intimacy": round(float(relationship.intimacy), 3),
                "tension": round(float(relationship.tension), 3),
                "pending": len(
                    [
                        item
                        for item in relationship.pending_promises
                        if isinstance(item, dict) and not item.get("done")
                    ]
                ),
            }
        return payload

    def _observe_longterm(self, event: AstrMessageEvent, response_text: str) -> None:
        if self.lt is None:
            return
        try:
            decision = event.get_extra(DECISION_EXTRA)
            result = self.memory_caller.write_longterm(
                event, response_text, decision=decision
            )
            if result.skipped and result.reason in {"roleplay", "irony"}:
                log_event(
                    LogCode.LONGTERM_RECALL,
                    session_id=str(getattr(event, "unified_msg_origin", "") or ""),
                    write_skipped=result.reason,
                )
        except Exception:  # noqa: BLE001
            pass

    async def _get_provider(self, session_id: str) -> Any:
        """解析长期记忆抽取用的 chat provider。"""
        return await self._resolve_provider(
            session_id, self.cfg.longterm.extract_provider_id
        )

    async def _get_judge_provider(self, session_id: str) -> Any:
        """解析话题判定用的 chat provider。"""
        return await self._resolve_provider(
            session_id, self.cfg.topic.judge_provider_id
        )

    async def _get_intent_provider(self, session_id: str) -> Any:
        """解析意图模型用的 chat provider。"""
        return await self._resolve_provider(
            session_id, self.cfg.intent.provider_id
        )

    async def _resolve_provider(self, session_id: str, provider_id: str = "") -> Any:
        """解析 chat provider（兼容 4.26 同步接口与 4.29 异步接口）。"""

        try:
            if provider_id:
                manager = getattr(self.context, "provider_manager", None)
                if manager is not None:
                    provider = await manager.get_provider_by_id(provider_id)
                    if provider is not None:
                        return provider
            getter = getattr(self.context, "get_using_provider_async", None)
            if callable(getter):
                return await getter(session_id)
            return self.context.get_using_provider(session_id)
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ 命令
    async def on_command(self, event: AstrMessageEvent):
        """执行 `/ctm` 子命令（仅管理员）。"""
        if not event.is_admin():
            yield event.plain_result("此命令仅管理员可用。")
            return
        text = await self.commands.dispatch(event, event.message_str)
        yield event.plain_result(text)

    # ------------------------------------------------------------------ LLM 工具
    @filter.llm_tool(name="memory_search")
    async def memory_search_tool(
        self,
        event: AstrMessageEvent,
        query: str,
        scope: str = "auto",
        limit: int = 8,
    ) -> str:
        """检索长期记忆（用户画像、偏好、约定、事件）。

        Args:
            query(string): 检索关键词或短句
            scope(string): auto / user / group
            limit(number): 返回条数 1-20
        """
        if self.lt is None or not self.cfg.longterm.tools_enabled:
            return "长期记忆未启用。"
        rows = self.memory_caller.search_longterm(
            event, query, scope=scope, limit=limit
        )
        if not rows:
            return "没有找到相关记忆。"
        return "\n".join(
            f"- [{row['kind']}] {row['content']} (id:{str(row['id'])[:8]})"
            for row in rows
        )

    @filter.llm_tool(name="memory_save")
    async def memory_save_tool(
        self,
        event: AstrMessageEvent,
        content: str,
        kind: str = "fact",
        slot_key: str = "",
    ) -> str:
        """保存一条长期记忆（仅当用户明确要求记住，或信息稳定且长期有用）。

        Args:
            content(string): 一句自包含陈述（<=80 字）
            kind(string): profile / preference / event / task / fact
            slot_key(string): 可选槽位，如 name / city
        """
        if self.lt is None or not self.cfg.longterm.tools_enabled:
            return "长期记忆未启用。"
        item = self.memory_caller.save_longterm(
            event, content, kind=kind, slot_key=slot_key
        )
        if item is None:
            return "记忆被拒绝（空、重复或敏感内容）。"
        return f"已记住（id:{str(item['id'])[:8]}）。"

    @filter.llm_tool(name="memory_forget")
    async def memory_forget_tool(
        self,
        event: AstrMessageEvent,
        memory_id: str = "",
        query: str = "",
    ) -> str:
        """删除长期记忆（用户要求遗忘或纠正错误信息时）。

        Args:
            memory_id(string): memory_search 返回的 id 前缀或完整 id
            query(string): 按内容包含匹配删除
        """
        if self.lt is None or not self.cfg.longterm.tools_enabled:
            return "长期记忆未启用。"
        result = self.memory_caller.revoke_longterm(
            event, memory_id, query=query
        )
        deleted = int(result.revoked or 0)
        return f"已删除 {deleted} 条记忆。" if deleted else "没有找到匹配记忆。"

    # ------------------------------------------------------------------ 内部
    # ------------------------------------------------------------------ 命令/页面只读门面（R3）
    def is_topic_disabled(self, session_id: str) -> bool:
        """本会话是否被 `/ctm topic off` 关闭话题判定。"""
        return session_id in self._topic_disabled

    def set_topic_disabled(self, session_id: str, disabled: bool) -> None:
        """设置本会话话题判定开关；`off` 保留有界集合语义。"""
        if disabled:
            bounded_add(self._topic_disabled, session_id)
        else:
            self._topic_disabled.discard(session_id)

    def is_expression_disabled(self, session_id: str) -> bool:
        """本会话是否被 `/ctm expression off` 关闭 EVL。"""
        return session_id in self._evl_disabled

    def set_expression_disabled(self, session_id: str, disabled: bool) -> None:
        """设置本会话 EVL 开关。"""
        if disabled:
            bounded_add(self._evl_disabled, session_id)
        else:
            self._evl_disabled.discard(session_id)

    async def persona_key_for(self, session_id: str) -> str:
        """供命令层读取当前会话 persona key。"""
        return await self._persona_key_for(session_id)

    def load_character_state(self, persona_key: str) -> Any:
        """供命令层读取已落库的角色状态。"""
        return self._load_character_state(persona_key)

    def save_character_state(self, state: Any) -> None:
        """供命令层写回角色状态（如 /ctm rest）。"""
        self._save_character_state(state)

    @property
    def proactive_available(self) -> bool:
        """主动行为管理器是否已装配（不暴露管理器内部）。"""
        return getattr(self, "_proactive", None) is not None

    @property
    def handler_binding(self) -> dict[str, Any]:
        """handler 绑定自检快照（只读副本）。"""
        return dict(getattr(self, "_handler_binding", None) or {})

    @property
    def plugin_set_state(self) -> str:
        return str(getattr(self, "_plugin_set_state", "unknown") or "unknown")

    @property
    def started_at(self) -> float:
        return float(getattr(self, "_started_at", 0.0) or 0.0)

    def archive_queue_size(self) -> int:
        """归档队列长度（供 `/ctm health` 与页面健康检查读取）。"""
        return self.archiver.queue_size()

    def _resolve_db_path(self) -> Path:
        """把配置里的 db_path 解析成绝对路径（相对路径基于插件数据目录）。"""
        raw = Path(self.cfg.db_path)
        if raw.is_absolute():
            return raw
        candidate = (self.data_dir / raw).resolve()
        if self.data_dir.resolve() not in candidate.parents and candidate != self.data_dir.resolve():
            return self.data_dir / "ctm.sqlite3"
        return candidate

    def _data_dir(self) -> str:
        """插件数据目录。"""
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

            base = Path(get_astrbot_plugin_data_path())
        except Exception:  # noqa: BLE001
            base = Path.home() / ".astrbot" / "data" / "plugin_data"
        return str(base / PLUGIN_NAME)

    def _emit_log(self, level: str, fields: dict[str, Any]) -> None:
        """把结构化日志转给 AstrBot logger。"""
        payload = " ".join(f"{key}={value}" for key, value in fields.items())
        message = f"[{PLUGIN_NAME}] {payload}"
        if level == "ERROR":
            logger.error(message)
        elif level == "WARNING":
            logger.warning(message)
        elif level == "DEBUG":
            logger.debug(message)
        else:
            logger.info(message)

    def _skip(self, reason: str, *, session_id: str = "-", **fields: Any) -> None:
        r"""记录一次"静默返回"。

        级别是 DEBUG（不刷屏），但**一定留痕**：用
        `grep -F '[astrbot_plugin_ctm]' | grep DEBUG_SKIP`（面板日志把级别调到
        DEBUG）就能看到每条消息卡在哪一步。

        Args:
            reason: 稳定的原因码（`disabled` / `mode_off` / `empty_text` / ...）。
            session_id: 会话标识。
            fields: 附加诊断字段。
        """
        self.diag.skips += 1
        if reason in ("empty_text", "empty_after_aggregate"):
            # 与 media/decision 计数对账：空文本很多却从未识别到媒体 = 组件类型没对上。
            self.diag.mark("empty_text_skip")
        log_event(LogCode.SKIP, session_id=session_id, reason=reason, **fields)

    def _on_aggregation_merged(self, items: int) -> None:
        """聚合真的合并了多条消息时记一次闭环（单条消息不算）。"""
        if int(items or 0) > 1:
            self.diag.mark("aggregation_merge")

    def _on_summary_generated(self, topic_id: int) -> None:
        """话题摘要真的写回后记一次闭环。"""
        self.diag.mark("summary")

    def _agg_anomaly(self, reason: str, key: tuple[str, str]) -> None:
        """聚合器异常（owner 等待超时、轮次溢出）→ 计数并记 WARN。"""
        self.diag.aggregation_anomalies += 1
        log_event(LogCode.AGGREGATION, session_id=key[0] if key else "-", reason=reason)
