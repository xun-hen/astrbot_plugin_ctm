"""感知层：把一条平台消息压成 `PerceptionSignal`（纯规则、无 IO）。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Any, Iterable, Sequence

from ..config import TopicConfig
from .enums import EmotionHint

NEGATIVE_WORDS: tuple[str, ...] = (
    "难过",
    "伤心",
    "生气",
    "愤怒",
    "焦虑",
    "害怕",
    "崩溃",
    "疲惫",
    "累了",
    "烦躁",
    "烦",
    "讨厌",
    "孤独",
    "委屈",
    "失望",
    "痛苦",
    "压力",
    "失眠",
)
POSITIVE_WORDS: tuple[str, ...] = (
    "开心",
    "高兴",
    "喜欢",
    "爱你",
    "谢谢",
    "太好了",
    "幸福",
    "激动",
    "期待",
    "感动",
    "满意",
    "哈哈",
)

COMMAND_PREFIXES_DEFAULT: tuple[str, ...] = ("/",)
#: 本插件注册的指令名（含别名）。
#: AstrBot 的 waking_check 在进入插件前就把唤醒前缀剥掉了，`/ctm doctor` 到
#: 插件里已是 `ctm doctor`，只比对前缀会漏判，去前缀后仍被当普通消息建话题
#: （真机已出现 4 条 `ctm doctor` / `ctm purge` 话题，v0.8.0-preview.3 修正）。
COMMAND_NAMES_DEFAULT: tuple[str, ...] = ("ctm", "topicweave", "话题织机")
#: 已知子命令。去前缀后只看首个 token 会误伤提问（「ctm 是什么插件」会被当指令），
#: 要求第二个 token 落在已知子命令里才算指令（2026-12-02 报告 P3-1）。
COMMAND_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "status", "doctor", "why", "topics", "memory", "longterm", "export",
        "replay", "switch", "stale", "purge", "topic", "health", "selfcheck",
        "check", "自检", "new", "off", "on", "forget", "list", "delete",
        "mark", "rename", "help", "?", "状态", "清理", "expression",
    }
)


_SYSTEM_BLOCK_RE = re.compile(r"^\s*(?:<system_|<system>|\[system_reminder\]|\[system\])", re.I)
_URL_ONLY_RE = re.compile(r"^(?:https?://\S+)(?:\s+(?:https?://\S+))*$", re.I)
_SHELL_CMD_RE = re.compile(
    r"^(?:\$\s*|#\s*)?(?:cat|ls|cd|echo|curl|wget|rm|cp|mv|grep|sed|awk|"
    r"python3?|pip3?|npm|node|git|docker|systemctl|sudo|chmod|mkdir|touch|"
    r"tail|head|find|ssh|scp|tar|unzip|apt|brew)\b",
    re.I,
)
_INTERNAL_ENUMS = frozenset(
    {
        "continue",
        "hard_switch",
        "soft_boundary",
        "new_topic",
        "judge_sim_continue",
        "judge_sim_new_topic",
    }
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
#: 入口直接跳过 CTM 的原因码（仍由 AstrBot 正常回复，只是不建话题/不注入）。
NON_CONVERSATIONAL_SKIP = frozenset(
    {"system_injection", "code_block", "url_only", "shell_command", "internal_enum"}
)


def non_conversational_reason(text: str, min_chars: int = 2) -> str:
    """判断一段文本是否「不适合作为对话/话题输入」。

    Returns:
        空串表示可对话；否则返回原因码：
        ``system_injection`` / ``code_block`` / ``url_only`` /
        ``shell_command`` / ``internal_enum`` / ``too_short``。

    Notes:
        纯媒体消息的占位文本（如 ``[图片×3]``）是可对话的，不在此拦截；
        系统注入块（AstrBot 的 ``<system_reminder>``）必须整条跳过。
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if _SYSTEM_BLOCK_RE.match(raw) or "<system_reminder" in low[:120]:
        return "system_injection"
    if raw.startswith("```") or "```" in raw:
        return "code_block"
    if _URL_ONLY_RE.match(raw):
        return "url_only"
    if _SHELL_CMD_RE.match(raw) and not _CJK_RE.search(raw):
        return "shell_command"
    token = low.strip("\u0060\'\" .\u3002\uff01!?\uff1f;\uff1b")
    if token in _INTERNAL_ENUMS or token.startswith("judge_sim_"):
        return "internal_enum"
    if len(re.sub(r"[\s\W_]+", "", raw)) < max(1, int(min_chars or 1)):
        return "too_short"
    return ""


def is_conversational(text: str, min_chars: int = 2) -> bool:
    """是否可对话；与 `non_conversational_reason` 互补。"""
    return not non_conversational_reason(text, min_chars)


@dataclass(frozen=True)
class PerceptionSignal:
    """单条消息的感知结果（不可变）。"""

    session_id: str
    user_id: str
    message_id: str
    text: str
    timestamp: float
    is_command: bool = False
    sticky_hit: bool = False
    sticky_keywords: tuple[str, ...] = ()
    emotion_hint: EmotionHint = EmotionHint.UNKNOWN
    emotion_score: float = 0.0
    length: int = 0
    has_question: bool = False
    #: 非对话原因码（空串=可对话）；用于入口净化与标题兜底。
    non_conversational: str = ""
    #: 本条消息里的媒体组件数（image/file/record/video）。
    #: 纯图消息的 `text` 是空串，只看文本会被误判成"空消息"（v0.8.5）。
    media_count: int = 0


@dataclass(frozen=True)
class PerceptionConfig:
    """感知层自己的配置视图。"""

    sticky_keywords: tuple[str, ...] = ()
    sticky_regex: tuple[str, ...] = ()
    command_prefixes: tuple[str, ...] = COMMAND_PREFIXES_DEFAULT
    min_length_for_judgement: int = 6


#: 视为"媒体"的消息组件类型；纯媒体消息的文本是空串。
#: 注意：AstrBot 真实组件的 `type` 是 `ComponentType.Image` 这类**枚举**，
#: `.value` 是首字母大写的 `"Image"`；早期实现直接 `str(type)` 会得到
#: `"ComponentType.Image"`，导致真机 media_count 恒为 0（2026-12-03 复核的根因）。
MEDIA_TYPES = frozenset({"image", "file", "record", "video"})

#: 表情包/斗图特征：命中就不计入媒体，避免一轮塞进十几张表情。
_STICKER_HINTS = ("表情", "sticker", "mface")


def component_type(component: Any) -> str:
    """把组件的类型归一化成小写字符串（枚举取 value，`Image` → `image`）。"""
    raw = getattr(component, "type", "")
    value = getattr(raw, "value", raw)
    return str(value or "").strip().lower()


def is_sticker(component: Any) -> bool:
    """判断图片组件是不是表情包（取不到特征时按普通图片处理）。"""
    if component_type(component) != "image":
        return False
    for attr in ("summary", "sub_type", "_type"):
        value = getattr(component, attr, None)
        if value is None:
            continue
        text = str(value).lower()
        if any(hint in text for hint in _STICKER_HINTS):
            return True
        if attr == "sub_type" and text in {"1", "sticker"}:
            return True
    return False


def media_components(event: Any) -> list[Any]:
    """取出事件消息链里的媒体组件（image/file/record/video）。

    Args:
        event: AstrBot 消息事件或测试替身。

    Returns:
        媒体组件列表；取不到时为空列表。
    """
    message_obj = getattr(event, "message_obj", None)
    components = getattr(message_obj, "message", None)
    if not isinstance(components, list):
        return []
    return [
        component
        for component in components
        if component_type(component) in MEDIA_TYPES and not is_sticker(component)
    ]


def component_types(event: Any) -> list[str]:
    """返回消息链里各组件的类型名（诊断用，避免日志只能写"空文本"）。"""
    message_obj = getattr(event, "message_obj", None)
    components = getattr(message_obj, "message", None)
    if not isinstance(components, list):
        return []
    return [
        str(getattr(component, "type", type(component).__name__))
        for component in components
    ]


MEDIA_PLACEHOLDER_RE = re.compile(r"^\[图片×\d+\]$")
MEDIA_PLACEHOLDER_TITLE = "图片消息"


def is_media_placeholder(text: str) -> bool:
    """判断一段文本是不是纯媒体占位（`[图片×N]`）。

    占位文本没有语义：不能拿去算字面相似度，也不能当话题标题。
    """
    return bool(MEDIA_PLACEHOLDER_RE.match((text or "").strip()))


def media_placeholder(event: Any) -> str:
    """纯媒体消息的占位文本（让话题判定/标题/摘要拿得到输入）。"""
    count = len(media_components(event))
    if count <= 0:
        return ""
    return f"[图片×{count}]"


def with_media_placeholder(event: Any, signal: Any) -> Any:
    """给纯媒体消息补占位文本。

    AstrBot 里纯图消息的 `message_str` 是空串；话题判定、标题、摘要、情绪都依赖
    文本，空串会让这条消息在认知链路里彻底消失（v0.8.5 修多图不聚合）。
    只补文本，不动消息链：图片仍由聚合器 `_reconstruct()` / 原事件带给下游。

    Args:
        event: 消息事件（会被补上 `message_str`）。
        signal: 感知结果。

    Returns:
        补过文本的感知结果；已有文本或无媒体时原样返回。
    """
    if getattr(signal, "text", ""):
        return signal
    placeholder = media_placeholder(event)
    if not placeholder:
        return signal
    try:
        event.message_str = placeholder
    except Exception:  # noqa: BLE001
        pass
    message_obj = getattr(event, "message_obj", None)
    if message_obj is not None:
        try:
            message_obj.message_str = placeholder
        except Exception:  # noqa: BLE001
            pass
    try:
        return replace(signal, text=placeholder, length=len(placeholder))
    except Exception:  # noqa: BLE001
        return signal


def _text_of(event: Any) -> str:
    """尽力从事件对象取纯文本，缺失时返回空串。"""
    text = getattr(event, "message_str", None)
    if isinstance(text, str):
        return text
    getter = getattr(event, "get_message_str", None)
    if callable(getter):
        try:
            value = getter()
            return value if isinstance(value, str) else ""
        except Exception:  # noqa: BLE001
            return ""
    return ""


class Perception:
    """规则感知器。"""

    def __init__(
        self,
        cfg: TopicConfig,
        command_prefixes: Sequence[str] = COMMAND_PREFIXES_DEFAULT,
        command_names: Sequence[str] = COMMAND_NAMES_DEFAULT,
    ) -> None:
        """初始化并预编译粘性正则；坏正则跳过，不影响启动。

        Args:
            cfg: 话题配置。
            command_prefixes: 指令前缀。
            command_names: 指令名（用于识别被框架剥掉前缀后的指令消息）。
        """
        self._cfg = cfg
        self._prefixes = tuple(command_prefixes)
        self._command_names = tuple(name.lower() for name in command_names if name)
        self._sticky_regexes: list[re.Pattern[str]] = []
        for pattern in cfg.sticky_regex:
            try:
                self._sticky_regexes.append(re.compile(pattern))
            except re.error:
                continue

    def extract(self, event: Any, *, now: float | None = None) -> PerceptionSignal:
        """把事件压成感知信号。

        Args:
            event: AstrBot 消息事件或测试替身。
            now: 时间戳；缺省取当前时间。

        Returns:
            `PerceptionSignal`。
        """
        text = _text_of(event).strip()
        session_id = str(getattr(event, "unified_msg_origin", "") or "")
        user_id = ""
        getter = getattr(event, "get_sender_id", None)
        if callable(getter):
            try:
                user_id = str(getter() or "")
            except Exception:  # noqa: BLE001
                user_id = ""
        message_id = ""
        message_obj = getattr(event, "message_obj", None)
        if message_obj is not None:
            message_id = str(getattr(message_obj, "message_id", "") or "")
        sticky, keywords = self._check_sticky(text, self._cfg.sticky_keywords)
        hint, score = self._detect_emotion(text)
        return PerceptionSignal(
            session_id=session_id,
            user_id=user_id,
            message_id=message_id,
            text=text,
            timestamp=time.time() if now is None else float(now),
            media_count=len(media_components(event)),
            is_command=self._looks_like_command(text),
            sticky_hit=sticky,
            sticky_keywords=keywords,
            emotion_hint=hint,
            emotion_score=score,
            length=len(re.sub(r"\s+", "", text)),
            has_question=self._is_question(text),
            non_conversational=non_conversational_reason(
                text, getattr(self._cfg, "min_conversational_chars", 2)
            ),
        )

    def _detect_emotion(self, text: str) -> tuple[EmotionHint, float]:
        """词表 + 标点粗判情绪。

        Args:
            text: 消息文本。

        Returns:
            `(情绪标签, 强度)`，强度 -1..1。
        """
        negative = sum(text.count(word) for word in NEGATIVE_WORDS)
        positive = sum(text.count(word) for word in POSITIVE_WORDS)
        if negative == positive:
            return EmotionHint.NEUTRAL, 0.0
        total = negative + positive
        raw = (positive - negative) / total
        if "！" in text or "!" in text:
            raw *= 1.2
        score = max(-1.0, min(1.0, raw))
        hint = EmotionHint.NEGATIVE if score < 0 else EmotionHint.POSITIVE
        return hint, score

    def _check_sticky(
        self,
        text: str,
        keywords: Sequence[str] | None = None,
    ) -> tuple[bool, tuple[str, ...]]:
        """检查粘性关键词与正则。

        Args:
            text: 消息文本。
            keywords: 覆盖默认关键词列表（测试用）。

        Returns:
            `(是否命中, 命中规则)`。
        """
        hits: list[str] = []
        custom_keywords = self._cfg.sticky_keywords if keywords is None else keywords
        hits.extend(word for word in custom_keywords if word and word in text)
        hits.extend(
            pattern.pattern for pattern in self._sticky_regexes if pattern.search(text)
        )
        return bool(hits), tuple(hits)

    def _looks_like_command(self, text: str) -> bool:
        """判断是否指令消息。

        两种命中方式：
        1. 文本以配置的前缀开头（`/ctm status`）；
        2. 框架已剥掉唤醒前缀，首个 token 就是本插件的指令名
           （`ctm status` / `topicweave ...`），见 `COMMAND_NAMES_DEFAULT`。
        """
        stripped = (text or "").lstrip()
        if not stripped:
            return False
        if any(stripped.startswith(prefix) for prefix in self._prefixes):
            return True
        parts = stripped.split()
        first = parts[0].lower() if parts else ""
        if first not in self._command_names:
            return False
        # 只有一个词（「ctm」）算指令；带参数的必须命中已知子命令，避免误伤提问。
        return len(parts) == 1 or parts[1].lower() in COMMAND_SUBCOMMANDS

    def _is_question(self, text: str) -> bool:
        """判断是否提问。"""
        stripped = (text or "").strip()
        if not stripped:
            return False
        if "？" in stripped or "?" in stripped:
            return True
        return stripped[-1:] in {"吗", "呢", "吧", "么"}


def iter_rule_hits(patterns: Iterable[re.Pattern[str]], text: str) -> list[str]:
    """返回所有命中的正则模式字符串。"""
    return [pattern.pattern for pattern in patterns if pattern.search(text)]
