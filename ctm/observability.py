"""可观测性：稳定日志码 + 进程内诊断计数（纯标准库）。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping

LOG_PREFIX = "[ctm]"


class LogCode(str, Enum):
    """稳定日志码。新增错误路径必须先在这里加码。

    前缀决定级别：`INFO_` / `DEBUG_` / `WARN_` / `ERROR_`。静默分支一律用
    `DEBUG_SKIP`，保证「消息进来了但没有决策」这件事永远可查、又不刷屏。
    """

    ENTRY = "INFO_ENTRY"
    DECISION = "INFO_DECISION"
    DROPPED = "INFO_DROPPED"
    LLM_REQUEST = "DEBUG_LLM_REQUEST"
    SKIP = "DEBUG_SKIP"
    NO_DECISION = "WARN_NO_DECISION"
    PREEMPTED = "WARN_PREEMPTED"
    AGGREGATION = "WARN_AGGREGATION"
    HANDLER_BINDING = "WARN_HANDLER_BINDING"
    PLUGIN_SET = "WARN_PLUGIN_SET"
    INJECTION_ERROR = "ERROR_INJECTION"
    BUDGET_OVERFLOW = "WARN_BUDGET_OVERFLOW"
    DUPLICATE_INJECTION = "WARN_DUPLICATE_INJECTION"
    PROMPT_GROWTH_CAPPED = "WARN_PROMPT_GROWTH_CAPPED"
    ADAPTER_FALLBACK = "WARN_ADAPTER_FALLBACK"
    STORE_ERROR = "ERROR_STORE"
    ARCHIVE_FAILED = "ERROR_ARCHIVE"
    ARCHIVE_DROPPED = "WARN_ARCHIVE_DROPPED"
    #: 消息被并进当前轮（follower 被消费）。INFO 级：线上可直接数"并了几条"。
    AGGREGATION_MERGED = "INFO_AGGREGATION_MERGED"
    #: 长期记忆召回（条数/字符数/预估 token/记忆 id），用于回答"到底注入了什么"。
    LONGTERM_RECALL = "INFO_LONGTERM_RECALL"
    #: 短期记忆召回（条目 id/分数/丢弃数），与 LONGTERM_RECALL 一起构成召回可观测。
    RECALL = "INFO_RECALL"
    #: 角色状态层（M1）：状态演进/注入（INFO，默认关闭时不出现）。
    CHARACTER = "INFO_CHARACTER"
    PERSONA = "INFO_PERSONA"
    PROACTIVE_SCENE = "WARN_PROACTIVE_SCENE"
    #: 表达编排（M3）：宿主回调异常只 WARN，不影响主链路。
    EXPRESSION = "WARN_EXPRESSION"
    #: 一次性判定纠正（M4）：设置/使用/过期（审计与日志同源）。
    OVERRIDE = "INFO_OVERRIDE"
    #: 主动行为（M2）：成功投递、宿主接管、发送失败、润色失败。
    PROACTIVE_SENT = "INFO_PROACTIVE_SENT"
    PROACTIVE_SEND = "WARN_PROACTIVE_SEND"
    PROACTIVE_CALLBACK = "WARN_PROACTIVE_CALLBACK"
    PROACTIVE_POLISH = "WARN_PROACTIVE_POLISH"


_Emitter = Callable[[str, Mapping[str, Any]], None]
_emit: _Emitter | None = None


def redact(text: str) -> str:
    """按 `len=xx sha1=abcdef` 脱敏记忆内容。"""
    raw = text or ""
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    return f"len={len(raw)} sha1={digest}"


def configure(emit: _Emitter) -> None:
    """绑定日志出口（由 main.py 在 initialize 时调用）。"""
    global _emit
    _emit = emit


def log_event(
    code: LogCode,
    *,
    session_id: str = "-",
    emit: _Emitter | None = None,
    **fields: Any,
) -> None:
    """输出一条结构化日志；异常一律吞掉。"""
    emitter = emit or _emit
    if emitter is None:
        return
    level = "INFO"
    if code.value.startswith("ERROR"):
        level = "ERROR"
    elif code.value.startswith("WARN"):
        level = "WARNING"
    elif code.value.startswith("DEBUG"):
        level = "DEBUG"
    payload = {
        "code": code.value,
        "session_id": session_id,
        **fields,
    }
    try:
        emitter(level, payload)
    except Exception:  # noqa: BLE001
        pass


@dataclass
class Diag:
    """进程内诊断计数。"""

    turns: int = 0
    decisions: int = 0
    no_decision: int = 0
    soft_switches: int = 0
    hard_switches: int = 0
    recall_items: int = 0
    dropped_items: int = 0
    injected_tokens: int = 0
    injection_errors: int = 0
    archive_failures: int = 0
    adapter_fallbacks: int = 0
    #: 长期记忆注入次数与字符数（2026-12-02 报告 P2-2：召回此前完全不可观测）。
    lt_recalls: int = 0
    lt_chars: int = 0
    # 入口可观测性：`entries` 与 `decisions` 的差值就是"进来了但没产出决策"的量。
    entries: int = 0
    llm_requests: int = 0
    skips: int = 0
    aggregation_anomalies: int = 0
    #: 被并进上一轮的消息数（follower），用来在线确认聚合是否真的在工作。
    aggregation_followers: int = 0
    # 心跳：最近一次入口消息 / 决策的时间戳（Unix 秒），供自检判断"多久没动静"。
    last_entry_at: float = 0.0
    last_decision_at: float = 0.0
    #: 功能闭环计数：证明"功能真的产出过"，而不是只有接线（2026-12-03 复核教训）。
    #: key 用见名知意的短名（media / aggregation_merge / recall / lt_recall / summary）。
    features: dict[str, int] = field(default_factory=dict)
    #: 每个功能最近一次成功产出的时间戳。
    feature_last: dict[str, float] = field(default_factory=dict)

    def mark(self, feature: str, now: float | None = None) -> None:
        """记录一次"功能真的产出了"（幂等安全，异常吞掉）。"""
        try:
            name = str(feature or "").strip()
            if not name:
                return
            self.features[name] = int(self.features.get(name, 0)) + 1
            self.feature_last[name] = time.time() if now is None else float(now)
        except Exception:  # noqa: BLE001 - 计数失败不能影响主流程
            pass

    def as_dict(self) -> dict[str, Any]:
        """导出为可 JSON 序列化的字典。"""
        return asdict(self)

    def reset(self) -> None:
        """清零所有计数。"""
        for name, value in self.as_dict().items():
            setattr(self, name, {} if isinstance(value, dict) else 0)
