"""话题状态机：软边界（压栈）、回溯（弹栈）、硬切（显式命令）。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..config import TopicConfig
from .enums import TopicStatus
from .perception import non_conversational_reason
from .textsim import SimilarityScorer, containment, topic_similarity

_PUNCT_RE = re.compile(r"[\s，。,.!?！？、；;：:\"'“”‘’（）()【】\[\]…~]+")
_MEDIA_PLACEHOLDER_RE = re.compile(r"^\[图片×\d+\]$")

#: 回溯护栏（v0.8.0-preview.2）：防止两个话题之间来回弹栈。
#: 当前话题上至少待过这么多轮才允许弹栈，避免刚软切就立刻弹回。
BACKTRACK_MIN_TURNS = 1
#: 回溯要求"更早话题"比"当前话题"至少高出的相似度余量。
BACKTRACK_MARGIN = 0.15
#: 刚切换过（`switch_cooldown_seconds` 内）时收紧余量，要求更明确的证据。
BACKTRACK_MARGIN_IN_COOLDOWN = 0.30
#: 话题栈最多保留多少层（v0.8.0-preview.3）。
#: 软切只压栈不出栈，长会话里栈会一路长到该会话的全部历史话题（真机出现过 11 层），
#: 一旦回溯命中早期话题就会一次弹掉十几层。这里给栈一个上限，超出时丢弃最早
#: 的节点（它们早已 archived，摘要不受影响），既限制内存也限制回溯深度。
TOPIC_STACK_LIMIT = 8


@dataclass
class TopicNode:
    """话题栈里的一个节点。"""

    topic_id: int
    title: str
    summary: str = ""
    status: TopicStatus = TopicStatus.ACTIVE
    created_at: float = 0.0
    last_active_at: float = 0.0
    topic_key: str | None = None


@dataclass
class TopicState:
    """一个会话的话题栈快照（栈顶为当前焦点）。"""

    session_id: str
    stack: list[TopicNode] = field(default_factory=list)
    current_topic: str = ""
    previous_topic: str | None = None
    turns_since_switch: int = 0
    last_switch_at: float = 0.0
    soft_boundary_pending: bool = False

    def focus(self) -> TopicNode | None:
        """返回当前焦点话题节点。"""
        return self.stack[-1] if self.stack else None

    def titles(self, limit: int | None = None) -> list[str]:
        """返回自栈顶向下的标题列表。"""
        titles = [node.title for node in reversed(self.stack)]
        return titles if limit is None else titles[:limit]


class TopicStateMachine:
    """话题栈的唯一写入者。"""

    def __init__(
        self,
        store: Any,
        cfg: TopicConfig,
        scorer: SimilarityScorer | None = None,
    ) -> None:
        """初始化。

        Args:
            store: `ctm.store.Store` 实例。
            cfg: 话题配置。
            scorer: 相似度打分器；None 时用词法兜底。
        """
        self._store = store
        self._cfg = cfg
        self._scorer = scorer

    def load(self, session_id: str) -> TopicState:
        """从库中恢复会话话题栈；读失败返回空状态。"""
        try:
            rows = self._store.load_topic_stack(session_id)
            session_state = self._store.load_session_state(session_id)
        except Exception:  # noqa: BLE001
            return TopicState(session_id=session_id)
        stack = [
            TopicNode(
                topic_id=int(row["id"]),
                title=str(row.get("title") or ""),
                summary=str(row.get("summary") or ""),
                status=TopicStatus(str(row.get("status") or "active")),
                created_at=float(row.get("created_at") or 0),
                last_active_at=float(row.get("last_active_at") or 0),
                topic_key=row.get("topic_key"),
            )
            for row in rows
        ]
        if len(stack) > TOPIC_STACK_LIMIT:
            # 旧库可能已经堆了十几层（软切只压栈）：读的时候截断，下次 save 落库。
            stack = stack[-TOPIC_STACK_LIMIT:]
        return TopicState(
            session_id=session_id,
            stack=stack,
            current_topic=stack[-1].title if stack else "",
            turns_since_switch=int(session_state.get("turns_since_switch", 0)),
            last_switch_at=float(session_state.get("last_switch_at", 0.0)),
            soft_boundary_pending=bool(
                session_state.get("soft_boundary_pending", False)
            ),
        )

    def save(self, state: TopicState) -> None:
        """把状态写回库（一次事务）。"""
        self._store.save_topic_stack(
            state.session_id, [node.topic_id for node in state.stack]
        )
        self._store.save_session_state(
            state.session_id,
            turns_since_switch=state.turns_since_switch,
            last_switch_at=state.last_switch_at,
            soft_boundary_pending=state.soft_boundary_pending,
        )

    def _similarity(self, topic_text: str, message: str) -> float:
        """话题相似度：自定义打分器优先，否则用 Overlap 系数。

        兜底路径（`verdict=None`，如判定关闭/失败）以前用 `topic_similarity` 的
        Jaccard，中文长标题对短句 ≈0，会每 `min_turns_before_switch` 轮误判软切；
        改用 Overlap 与 `topic_judge` 同口径（复核报告遗留项）。
        """
        if self._scorer is not None:
            return topic_similarity(topic_text, message, self._scorer)
        return containment(topic_text, message)

    def should_soft_boundary(
        self,
        signal: Any,
        state: TopicState,
        verdict: Any | None = None,
    ) -> bool:
        """判定本轮是否触发软边界。

        Args:
            signal: PerceptionSignal。
            state: 当前话题状态。
            verdict: 话题判定结果（`topic_judge.Verdict`）；None 时退回纯启发式。

        Returns:
            是否软切。
        """
        cfg = self._cfg
        if not cfg.auto_switch_enabled:
            return False
        if getattr(signal, "is_command", False):
            return False
        if self.is_sticky(signal):
            return False
        if int(getattr(signal, "length", 0) or 0) < cfg.judge_min_message_length:
            return False
        if state.turns_since_switch < cfg.min_turns_before_switch:
            return False
        now = restore_clock()
        if state.last_switch_at and now - state.last_switch_at < cfg.switch_cooldown_seconds:
            return False
        if not state.stack:
            return False
        if verdict is not None:
            return bool(getattr(verdict, "is_new_topic", False))
        current = state.focus()
        focus_text = f"{current.title} {current.summary}".strip() if current else ""
        similarity = self._similarity(focus_text, signal.text)
        if similarity >= cfg.topic_threshold:
            return False
        new_intent = detect_new_intent(signal.text, cfg.new_intent_markers)
        return new_intent or similarity < cfg.topic_threshold * 0.7

    def soft_boundary(
        self, signal: Any, state: TopicState, new_topic_title: str
    ) -> TopicState:
        """压栈并建立新话题（不清空上下文）。"""
        now = restore_clock()
        old = state.focus()
        title = new_topic_title.strip() or self.title_for(getattr(signal, "text", ""))
        new_id = self._store.create_topic(state.session_id, title)
        if old is not None:
            self._store.update_topic(
                old.topic_id,
                status=TopicStatus.ARCHIVED.value,
                last_active_at=now,
            )
        node = TopicNode(
            topic_id=new_id,
            title=title,
            status=TopicStatus.ACTIVE,
            created_at=now,
            last_active_at=now,
        )
        state.stack.append(node)
        while len(state.stack) > TOPIC_STACK_LIMIT:
            # 只丢最早的：它已 archived，摘要已在它自己那次软切时生成。
            state.stack.pop(0)
        state.current_topic = title
        state.previous_topic = old.title if old else None
        state.turns_since_switch = 0
        state.last_switch_at = now
        state.soft_boundary_pending = True
        self.save(state)
        return state

    def should_pop_back(self, signal: Any, state: TopicState) -> bool:
        """判定用户是否在回溯旧话题（`backtrack_target` 的布尔形式）。"""
        return self.backtrack_target(signal, state) is not None

    def backtrack_target(self, signal: Any, state: TopicState) -> int | None:
        """找出应回溯到的旧话题在栈中的下标；不满足护栏时返回 None。

        与软切共用相似度口径，并加三道护栏（v0.8.0-preview.2）：
        1. 当前话题上至少待过 `BACKTRACK_MIN_TURNS` 轮，避免刚切换就弹回；
        2. 更早话题的相似度必须比当前话题高 `BACKTRACK_MARGIN`（切换冷却窗口内
           提高到 `BACKTRACK_MARGIN_IN_COOLDOWN`），避免"两边都沾一点"时来回跳；
        3. 当前话题本身相似度已达阈值时按延续处理，不弹栈。

        注意：命中的是**整栈中最相似的**旧话题，不是栈顶下一层，因此多级栈
        也能一次回到正确话题。

        Args:
            signal: 感知信号。
            state: 当前话题状态。

        Returns:
            栈内下标（0 为最早话题）；不满足条件返回 None。
        """
        if len(state.stack) < 2:
            return None
        if getattr(signal, "is_command", False):
            return None
        if self.is_sticky(signal):
            return None
        if detect_new_intent(signal.text, self._cfg.new_intent_markers):
            return None
        if int(getattr(state, "turns_since_switch", 0) or 0) < BACKTRACK_MIN_TURNS:
            return None
        current = state.focus()
        focus_text = f"{current.title} {current.summary}".strip() if current else ""
        current_similarity = self._similarity(focus_text, getattr(signal, "text", ""))
        if current_similarity >= self._cfg.topic_threshold:
            return None
        best_index: int | None = None
        best = 0.0
        for index, node in enumerate(state.stack[:-1]):
            similarity = self._similarity(
                f"{node.title} {node.summary}", getattr(signal, "text", "")
            )
            if similarity > best:
                best = similarity
                best_index = index
        if best_index is None or best < self._cfg.topic_threshold:
            return None
        margin = BACKTRACK_MARGIN
        now = restore_clock()
        in_cooldown = bool(
            state.last_switch_at
            and now - state.last_switch_at < self._cfg.switch_cooldown_seconds
        )
        if in_cooldown:
            margin = BACKTRACK_MARGIN_IN_COOLDOWN
        if best - current_similarity < margin:
            return None
        return best_index

    def pop_to_previous(
        self, signal: Any, state: TopicState, target_index: int | None = None
    ) -> list[TopicNode]:
        """用户回溯旧话题：弹栈并把目标话题恢复为活跃。

        一次弹掉目标话题之上的全部节点，因此"更早话题"在栈中任意深度都能到达。

        被弹下的节点标记为 `archived`（v0.8.0-preview.3）。历史上这里写的是
        `popped`，但全仓没有任何地方读它，而 `list_topics()` 默认只查
        active/archived —— 结果是回溯一次就有若干条真实话题从状态页、导出以外
        的入口消失（真机出现 9 条孤儿）。`TopicStatus.POPPED_LEGACY` 仅作为旧库字符串常量保留。

        Args:
            signal: 感知信号（保留以对齐调用约定）。
            state: 当前状态。
            target_index: 目标话题下标；None 时退回栈顶下一层（旧行为兼容）。

        Returns:
            被弹下的节点列表（栈顶在前）；没有弹动时为空列表。
        """
        if len(state.stack) < 2:
            return []
        if target_index is None:
            target_index = len(state.stack) - 2
        target_index = max(0, min(int(target_index), len(state.stack) - 2))
        now = restore_clock()
        popped = state.stack[target_index + 1 :]
        del state.stack[target_index + 1 :]
        for node in popped:
            self._store.update_topic(
                node.topic_id,
                status=TopicStatus.ARCHIVED.value,
                last_active_at=now,
            )
        restored = state.focus()
        if restored is not None:
            restored.status = TopicStatus.ACTIVE
            self._store.update_topic(
                restored.topic_id,
                status=TopicStatus.ACTIVE.value,
                last_active_at=now,
            )
            state.current_topic = restored.title
        state.previous_topic = popped[-1].title if popped else None
        state.turns_since_switch = 0
        state.last_switch_at = now
        state.soft_boundary_pending = True
        self.save(state)
        return popped

    def hard_switch(self, signal: Any, state: TopicState) -> TopicState:
        """执行硬切换（清空栈，旧话题保留为 archived）。"""
        now = restore_clock()
        for node in state.stack:
            self._store.update_topic(
                node.topic_id,
                status=TopicStatus.ARCHIVED.value,
                last_active_at=now,
            )
        state.stack = []
        state.current_topic = ""
        state.previous_topic = None
        state.turns_since_switch = 0
        state.last_switch_at = now
        state.soft_boundary_pending = False
        self.save(state)
        return state

    def title_for(self, text: str) -> str:
        """为新话题取规则标题；纯媒体占位给固定标题。"""
        if _MEDIA_PLACEHOLDER_RE.match((text or "").strip()):
            return "图片消息"
        if non_conversational_reason(text):
            return "未命名对话"
        cleaned = _PUNCT_RE.sub(" ", text or "").strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned:
            return "新话题"
        return cleaned[:16] + ("…" if len(cleaned) > 16 else "")

    def is_sticky(self, signal: Any) -> bool:
        """判断粘性命中。"""
        return bool(getattr(signal, "sticky_hit", False))


def detect_new_intent(text: str, markers: Iterable[str]) -> bool:
    """规则判断是否出现"新意图"线索。"""
    stripped = (text or "").strip()
    if not stripped:
        return False
    return any(marker and marker in stripped for marker in markers)


def restore_clock(now: float | None = None) -> float:
    """统一的时间来源，便于测试注入。"""
    return time.time() if now is None else float(now)
