"""记忆模块与 core 共享的数据对象（纯数据，不导入 core）。

这里只定义 memory / core 两层之间的显式数据契约；不涉及数据库与异步。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RecallRequest:
    """一次召回请求。人格/关系/预算都由调用方传进来，memory 不读运行态。"""

    channel: str = "short"  # short | long
    session_id: str = ""
    platform_id: str = ""
    sender_id: str = ""
    group_id: str = ""
    is_group: bool = False
    query: str = ""
    topic_text: str = ""
    emotion_score: float = 0.0
    max_tokens: int | None = None
    max_items: int | None = None
    persona_mode: str = ""
    relationship: dict[str, Any] = field(default_factory=dict)
    allow_agentic: bool = False
    agentic_budget: int = 0
    agentic_max_rounds: int = 2
    cursor: str = ""


@dataclass
class RecallCandidate:
    """统一候选（不绑定某个存储实现）。"""

    id: str
    source: str
    kind: str
    content: str
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    conflict_flags: list[str] = field(default_factory=list)


@dataclass
class ConflictFlag:
    """冲突标记：只标记，不消解。"""

    kind: str
    reason: str
    candidate_ids: list[str] = field(default_factory=list)
    detail: str = ""


@dataclass
class RecallResponse:
    """召回归一化结果。`degraded=True` 时必须带原因与降级策略。"""

    channel: str = ""
    candidates: list[RecallCandidate] = field(default_factory=list)
    text: str = ""
    consumed_tokens: int = 0
    consumed_items: int = 0
    budget_tokens: int = 0
    degraded: bool = False
    degraded_reason: str = ""
    degraded_strategy: str = ""
    conflict_flags: list[ConflictFlag] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    hits: int = 0
    injected: int = 0
    cut: int = 0
    explored: bool = False
    cursor: str = ""
    next_cursor: str = ""
    agentic_rounds: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PersonaState:
    """L/M/S 人格状态快照；L 只允许白名单维度，锚点是边界不是身份。"""

    persona_key: str = "default"
    L: dict[str, float] = field(default_factory=dict)
    M: dict[str, Any] = field(default_factory=dict)
    S: dict[str, Any] = field(default_factory=dict)
    anchor: dict[str, float] = field(default_factory=dict)
    updated_at: float = 0.0
    version: int = 1
    candidates: list[dict[str, Any]] = field(default_factory=list)
    turns_since_L: int = 0
    last_L_change_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "persona_key": self.persona_key,
            "L": dict(self.L),
            "M": dict(self.M),
            "S": dict(self.S),
            "anchor": dict(self.anchor),
            "updated_at": self.updated_at,
            "version": self.version,
            "candidates": list(self.candidates),
            "turns_since_L": self.turns_since_L,
            "last_L_change_at": self.last_L_change_at,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "PersonaState":
        if not isinstance(data, dict):
            return cls()
        return cls(
            persona_key=str(data.get("persona_key") or "default"),
            L=dict(data.get("L") or {}),
            M=dict(data.get("M") or {}),
            S=dict(data.get("S") or {}),
            anchor=dict(data.get("anchor") or {}),
            updated_at=float(data.get("updated_at") or 0.0),
            version=int(data.get("version") or 1),
            candidates=list(data.get("candidates") or []),
            turns_since_L=int(data.get("turns_since_L") or 0),
            last_L_change_at=float(data.get("last_L_change_at") or 0.0),
        )


@dataclass(frozen=True)
class PersonaSignal:
    signal_id: str
    persona_key: str
    source: str
    kind: str
    target_layer: str
    trait_dim: str | None
    direction: float
    strength: float
    evidence_text: str
    is_roleplay: bool = False
    is_irony: bool = False
    session_id: str = ""
    turn_id: str = ""
    timestamp: float = 0.0


@dataclass
class EvolutionDecision:
    applied: bool
    layer: str
    field: str
    old_value: Any = None
    new_value: Any = None
    reason: str = ""
    evidence_ids: list[str] = field(default_factory=list)
    change_id: str = ""


@dataclass(frozen=True)
class WriteEvent:
    """一轮写入事件；is_roleplay/is_irony 由 core 填，memory 据此拦截误写入。"""

    session_id: str = ""
    platform_id: str = ""
    sender_id: str = ""
    group_id: str = ""
    is_group: bool = False
    user_text: str = ""
    assistant_text: str = ""
    is_roleplay: bool = False
    is_irony: bool = False
    source_turn_id: str = ""
    occurred_at: float = 0.0
    revision: int = 0


@dataclass
class WriteResult:
    queued: bool = False
    skipped: bool = False
    reason: str = ""
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RevokeRequest:
    """撤销/遗忘请求。memory_id 为空时按 slot_key/query 批量撤销。"""

    session_id: str = ""
    platform_id: str = ""
    sender_id: str = ""
    group_id: str = ""
    is_group: bool = False
    memory_id: str = ""
    slot_key: str = ""
    query: str = ""
    scope: str = "auto"


@dataclass
class RevokeResult:
    revoked: int = 0
    ok: bool = False
    reason: str = ""
