"""联合决策：把感知、话题、记忆、关系合成一个 `TurnDecision`。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from ..config import Config
from .enums import EmotionHint, PersonaMode, TopicAction
from .core.injection import InjectionBuilder
from .memory_store import RecallItem
from .relationship import RelationshipState

TENSION_HIGH = 0.5
INTIMACY_HIGH = 0.6


@dataclass(frozen=True)
class TurnDecision:
    """一轮的完整决策（不可变）。"""

    turn_id: str
    session_id: str
    topic_action: TopicAction
    current_topic: str
    previous_topic: str | None
    persona_mode: PersonaMode
    recall_items: list[RecallItem]
    injection_budget: int
    estimated_tokens: int
    dropped_items: list[dict[str, Any]]
    reason: str
    relationship: RelationshipState | None = None
    soft_boundary_pending: bool = False
    #: 话题判定的可解释字段（来自 `topic_judge.Verdict`），供 `/ctm why` 回放。
    judge_verdict: str = ""
    judge_source: str = ""
    judge_similarity: float = 0.0
    judge_reason: str = ""
    #: 表达意图（M3）；`expression.enabled=false` 时为 None，`to_dict()` 不输出该字段。
    expression: dict[str, Any] | None = None
    #: 意图推理结果（规则/模型）；关闭时为 None，`to_dict()` 不输出该字段。
    intent: dict[str, Any] | None = None
    #: 记忆预算账本：短期装箱 + 长期实际注入 + agentic 每轮累计（token 估算）。
    memory_consumed_tokens: int = 0
    #: 记忆结构化诊断（degraded / conflict_flags / agentic_rounds）。
    memory_diag: dict[str, Any] | None = None
    #: 人格状态层（L/M/S）消耗与诊断；关闭时不输出这些字段。
    persona_consumed_tokens: int = 0
    persona_diag: dict[str, Any] | None = None
    #: 本轮来源：user_turn / proactive_followup；scheduled_turn 标识跟进定时消息。
    turn_source: str = ""
    scheduled_turn: bool = False

    def to_dict(self) -> dict[str, Any]:
        """导出为可 JSON 序列化的字典（expression 关闭时不出现）。"""
        payload = {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "topic_action": self.topic_action.value,
            "current_topic": self.current_topic,
            "previous_topic": self.previous_topic,
            "persona_mode": self.persona_mode.value,
            "recall_items": [
                {
                    "memory_id": item.memory_id,
                    "type": item.memory_type.value,
                    "score": round(item.score, 4),
                }
                for item in self.recall_items
            ],
            "injection_budget": self.injection_budget,
            "estimated_tokens": self.estimated_tokens,
            "dropped_items": self.dropped_items,
            "reason": self.reason,
            "soft_boundary_pending": self.soft_boundary_pending,
            "judge_verdict": self.judge_verdict,
            "judge_source": self.judge_source,
            "judge_similarity": self.judge_similarity,
            "judge_reason": self.judge_reason,
        }
        if self.expression is not None:
            payload["expression"] = self.expression
        if self.intent is not None:
            payload["intent"] = self.intent
        if self.memory_consumed_tokens:
            payload["memory_consumed_tokens"] = self.memory_consumed_tokens
        if self.memory_diag is not None:
            payload["memory_diag"] = self.memory_diag
        if self.persona_consumed_tokens:
            payload["persona_consumed_tokens"] = self.persona_consumed_tokens
        if self.persona_diag is not None:
            payload["persona_diag"] = self.persona_diag
        if self.turn_source:
            payload["turn_source"] = self.turn_source
        if self.scheduled_turn:
            payload["scheduled_turn"] = self.scheduled_turn
        return payload


class Cognition:
    """决策器：除生成 turn_id 外无副作用。"""

    def __init__(self, cfg: Config, packer: InjectionBuilder, topic_sm: Any) -> None:
        """初始化。

        Args:
            cfg: 全量配置。
            packer: 预算装箱器。
            topic_sm: 话题状态机（只读判定，不改状态）。
        """
        self._cfg = cfg
        self._packer = packer
        self._topic_sm = topic_sm

    def decide(
        self,
        signal: Any,
        state: Any,
        candidates: list[RecallItem],
        relationship: RelationshipState,
        *,
        force_hard: bool = False,
        verdict: Any | None = None,
        forced_action: TopicAction | None = None,
        intent: Any | None = None,
    ) -> TurnDecision:
        """产出一轮决策。"""
        action = (
            forced_action
            if forced_action is not None
            else self._topic_action(signal, state, force_hard, verdict)
        )
        persona = self._pick_persona(signal, state, relationship)
        ordered = sorted(candidates, key=lambda item: item.score, reverse=True)
        try:
            plan = self._packer.plan(
                current_topic=str(getattr(state, "current_topic", "") or ""),
                previous_topic=getattr(state, "previous_topic", None),
                topic_action=action,
                persona_mode=persona,
                relationship=relationship,
                candidates=ordered,
            )
        except Exception:  # noqa: BLE001
            plan = None
        budget = self._cfg.memory.injection_budget_tokens
        kept = list(plan.kept) if plan else []
        dropped = list(plan.dropped) if plan else []
        estimated = plan.used_tokens if plan else 0
        reason = (
            f"action={action.value}; persona={persona.value}; "
            f"kept={len(kept)}; dropped={len(dropped)}; "
            f"tokens={estimated}/{budget}; "
            f"emotion={summarize_emotion(signal.emotion_hint, signal.emotion_score)}"
        )
        judge_verdict = str(getattr(verdict, "verdict", "") or "") if verdict else ""
        judge_source = str(getattr(verdict, "source", "") or "") if verdict else ""
        judge_similarity = float(getattr(verdict, "similarity", 0.0) or 0.0) if verdict else 0.0
        judge_reason = str(getattr(verdict, "reason", "") or "") if verdict else ""
        if judge_verdict:
            reason += f"; judge={judge_verdict}/{judge_source} sim={judge_similarity:.2f}"
        intent_payload = (
            intent.to_dict()
            if intent is not None and hasattr(intent, "to_dict")
            else intent
        )
        return TurnDecision(
            turn_id=self._new_turn_id(),
            session_id=str(getattr(signal, "session_id", "")),
            topic_action=action,
            current_topic=str(getattr(state, "current_topic", "") or ""),
            previous_topic=getattr(state, "previous_topic", None),
            persona_mode=persona,
            recall_items=kept,
            injection_budget=budget,
            estimated_tokens=estimated,
            dropped_items=dropped,
            reason=reason,
            relationship=relationship,
            soft_boundary_pending=bool(
                getattr(state, "soft_boundary_pending", False)
                or action == TopicAction.SOFT_BOUNDARY
            ),
            judge_verdict=judge_verdict,
            judge_source=judge_source,
            judge_similarity=judge_similarity,
            judge_reason=judge_reason,
            intent=intent_payload if isinstance(intent_payload, dict) else None,
        )

    def _topic_action(
        self,
        signal: Any,
        state: Any,
        force_hard: bool,
        verdict: Any | None = None,
    ) -> TopicAction:
        """决定本轮话题动作（只决定，不修改状态）。"""
        if force_hard:
            return TopicAction.HARD_SWITCH
        try:
            if self._topic_sm.should_soft_boundary(signal, state, verdict):
                if self._cfg.topic.auto_switch_strategy == "hard":
                    return TopicAction.HARD_SWITCH
                return TopicAction.SOFT_BOUNDARY
        except Exception:  # noqa: BLE001
            return TopicAction.CONTINUE
        return TopicAction.CONTINUE

    def _pick_persona(
        self, signal: Any, state: Any, relationship: RelationshipState
    ) -> PersonaMode:
        """按优先级选择人格模式。"""
        if getattr(signal, "sticky_hit", False) or relationship.tension >= TENSION_HIGH:
            return PersonaMode.SERIOUS
        if (
            getattr(signal, "emotion_hint", EmotionHint.UNKNOWN)
            == EmotionHint.NEGATIVE
            and relationship.tension < TENSION_HIGH
        ):
            return PersonaMode.COMFORT
        if (
            getattr(signal, "emotion_hint", EmotionHint.UNKNOWN) == EmotionHint.POSITIVE
            and relationship.intimacy >= INTIMACY_HIGH
        ):
            return PersonaMode.PLAYFUL
        return PersonaMode.DAILY

    def _new_turn_id(self) -> str:
        """生成轮次 ID。"""
        return uuid.uuid4().hex


def summarize_emotion(hint: EmotionHint, score: float) -> str:
    """把情绪标签压成日志短串。"""
    return f"{hint.value}({score:+.2f})"
