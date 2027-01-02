"""召回打分与 Prompt 块渲染（纯标准库）。"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .config import LongTermConfig
from .prompts import KIND_LABELS, MEMORY_CONTEXT_FOOTER, MEMORY_CONTEXT_HEADER

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_MAX_ITEM_CHARS = 200

#: 同一次注入内两条记忆的字符 2-gram Overlap 超过它 → 只留分数高的一条。
#: 2026-12-08 报告问题 1：同一轮注入高度重复（越聊越像复制粘贴）。
NEAR_DUP_THRESHOLD = 0.82
#: usage 负反馈：被反复注入的条目轻微降权（最多 -0.06），给长尾条目机会。
REPETITION_PENALTY = 0.06
#: 探索位最低分：全部入选者都被用过时，尝试换入一条从未注入的候选。
EXPLORE_MIN_SCORE = 0.08


def _bigrams(text: str) -> set[str]:
    """字符 2-gram 集合（与 manager 的同义合并同一口径）。"""
    cleaned = re.sub(r"[\s\W_]+", "", (text or "").lower())
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[index : index + 2] for index in range(len(cleaned) - 1)}


def _overlap(left: str, right: str) -> float:
    """字符 2-gram 的 Overlap 系数（0..1）。"""
    a = _bigrams(left)
    b = _bigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _build_corpus_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """为 BM25 风格词面权重统计候选集内的 df / 平均文档长度。"""
    df: dict[str, int] = {}
    total_len = 0
    for row in rows:
        tokens = tokenize(
            f"{row.get('slot_key') or ''} {row.get('content') or ''}"
        )
        total_len += len(tokens)
        for token in tokens:
            df[token] = df.get(token, 0) + 1
    n = max(1, len(rows))
    return {"n": n, "df": df, "avgdl": max(1.0, total_len / n)}


def _bm25_lexical(
    query_tokens: set[str],
    item_tokens: set[str],
    *,
    item_len: int,
    stats: dict[str, Any] | None,
) -> float:
    """IDF/BM25 风格的 0..1 词面分；无 corpus 时返回 -1 走旧 overlap。"""
    if not query_tokens or not item_tokens or not stats:
        return -1.0
    n = int(stats.get("n") or 1)
    avgdl = max(1.0, float(stats.get("avgdl") or 1.0))
    df: dict[str, int] = stats.get("df") or {}
    k1, b = 1.2, 0.75
    total_idf = 0.0
    hit = 0.0
    for token in query_tokens:
        freq = int(df.get(token, 0))
        idf = math.log(1.0 + (n - freq + 0.5) / (freq + 0.5))
        total_idf += idf
        if token in item_tokens:
            tf = 1.0
            denom = tf + k1 * (1.0 - b + b * item_len / avgdl)
            hit += idf * (tf * (k1 + 1.0) / max(1e-9, denom))
    if total_idf <= 0:
        return 0.0
    return max(0.0, min(1.0, hit / total_idf))


def _drop(row: dict[str, Any], reason: str, score: float | None = None) -> dict[str, Any]:
    """构造一条"被本层丢弃"的可观测记录（id 截断，避免日志过长）。"""
    return {
        "id": str(row.get("id") or "")[:8],
        "reason": reason,
        "score": round(float(score), 3) if score is not None else None,
    }


def _identifier_parts(word: str) -> set[str]:
    """把 `judge_min_message_length` / `minMessageLength` 切成可命中的片段。

    召回的词面项用「短边占比」计分：查询「判定阈值」是中文，永远撞不上
    一整个 `judge_min_message_length` 标识符；切成 `judge` / `min` / `message`
    等片段后，用户只要提到其中任意一个词就能命中（问题 4）。
    """
    parts: set[str] = set()
    for fragment in re.split(r"[_\-.]+", word or ""):
        for piece in _CAMEL_RE.split(fragment):
            piece = piece.lower()
            if len(piece) >= 2:
                parts.add(piece)
    return parts


def estimate_tokens(text: str) -> int:
    """估算中英混排文本的 Token 数（仅用于预算，不用于计费）。

    Args:
        text: 任意文本。

    Returns:
        估算值；空文本返回 0。
    """
    if not text:
        return 0
    cjk_chars = sum(len(run) for run in _CJK_RUN_RE.findall(text))
    latin_words = len(_WORD_RE.findall(text.lower()))
    return max(1, math.ceil((cjk_chars * 0.6) + (latin_words * 1.3)))


def tokenize(text: str) -> set[str]:
    """把文本切成词面 Token（中文用字符 + 二元组近似，标识符按 `_`/驼峰切分）。

    Args:
        text: 任意文本。

    Returns:
        小写 Token 集合。
    """
    raw = text or ""
    lowered = raw.lower()
    tokens: set[str] = set(_WORD_RE.findall(lowered))
    # 标识符片段：在保留大小写的原始文本上切，才能识别驼峰边界。
    for word in _WORD_RE.findall(raw):
        tokens |= _identifier_parts(word)
    for run in _CJK_RUN_RE.findall(lowered):
        for char in run:
            tokens.add(char)
        for index in range(len(run) - 1):
            tokens.add(run[index : index + 2])
    return tokens


@dataclass
class RecallResult:
    """一次召回的结果（含可观测统计）。"""

    rows: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    tokens: int = 0
    #: 与 `rows` 对齐的最终分数（日志/页面用）。
    scores: list[float] = field(default_factory=list)
    #: 候选命中总数（未裁剪前），用于日志对账。
    hits: int = 0
    #: 被本层丢弃的候选（reason = min_score / slot_conflict / near_dup /
    #: budget / max_items / profile_cap）。
    dropped: list[dict[str, Any]] = field(default_factory=list)
    #: 是否触发了低使用条目的探索位。
    explored: bool = False

    @property
    def empty(self) -> bool:
        """是否没有命中任何记忆。"""
        return not self.rows


class Retriever:
    """按词面、重要度与新近度排序并装箱。"""

    def __init__(self, cfg: LongTermConfig) -> None:
        """初始化。

        Args:
            cfg: 长期记忆配置。
        """
        self.cfg = cfg

    def score(
        self,
        row: dict[str, Any],
        *,
        query_tokens: set[str],
        now: float,
        corpus_stats: dict[str, Any] | None = None,
    ) -> float:
        """给一条候选打分。

        Args:
            row: `lt_memories` 行（dict）。
            query_tokens: 当前消息的 Token 集合。
            now: 当前 Unix 秒。

        Returns:
            0..1 的分数。
        """
        item_tokens = tokenize(f"{row.get('slot_key') or ''} {row.get('content') or ''}")
        overlap = len(query_tokens & item_tokens)
        lexical = overlap / max(1, len(query_tokens)) if query_tokens else 0.0
        if self.cfg.recall_bm25_enabled:
            bm25 = _bm25_lexical(
                query_tokens,
                item_tokens,
                item_len=len(item_tokens),
                stats=corpus_stats,
            )
            if bm25 >= 0:
                # 保留原 overlap 的稳定直觉，叠加 IDF/长度归一化，避免高频词霸榜。
                lexical = 0.45 * lexical + 0.55 * bm25

        age_days = max(0.0, (now - float(row.get("updated_at") or now)) / 86400.0)
        recency = 0.5 ** (age_days / max(1.0, self.cfg.recall_half_life_days))

        weights = (
            self.cfg.w_lexical,
            self.cfg.w_importance,
            self.cfg.w_recency,
        )
        total = sum(weights) or 1.0
        score = (
            lexical * self.cfg.w_lexical
            + float(row.get("importance") or 0.0) * self.cfg.w_importance
            + recency * self.cfg.w_recency
        ) / total

        if row.get("kind") == "profile" and float(row.get("importance") or 0) >= 0.8:
            score = max(score, 0.62)
        # usage 负反馈（2026-12-08 报告问题 1）：被反复注入的条目要轻微降权，
        # 否则同分选手永远霸榜、长尾记忆永远没有出头之日。
        use_count = int(row.get("use_count") or 0)
        if use_count > 0:
            last_used = float(row.get("last_used_at") or 0.0)
            days = max(0.0, (now - last_used) / 86400.0) if last_used else 30.0
            freshness = 0.5 ** (days / 7.0)
            repetition = min(1.0, use_count / 8.0) * freshness
            score = max(0.0, score - REPETITION_PENALTY * repetition)
        return score

    def _collapse_slots(
        self, rows: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """同槽位冲突只保留 updated_at 最新的一条（其余记 slot_conflict）。"""
        dropped: list[dict[str, Any]] = []
        # 1) 同槽位冲突取最新（2026-12-08 报告问题 2）：同一 (kind, slot_key)
        #    只保留 updated_at 最新的一条，其余不进候选并记 slot_conflict。
        by_slot: dict[tuple[str, str], dict[str, Any]] = {}
        merged_rows: list[dict[str, Any]] = []
        for row in rows:
            slot_key = str(row.get("slot_key") or "")
            if not slot_key:
                merged_rows.append(row)
                continue
            key = (str(row.get("kind")), slot_key)
            current = by_slot.get(key)
            if current is None:
                by_slot[key] = row
                continue
            newer, older = (
                (row, current)
                if float(row.get("updated_at") or 0) >= float(current.get("updated_at") or 0)
                else (current, row)
            )
            by_slot[key] = newer
            dropped.append(_drop(older, "slot_conflict"))
        merged_rows.extend(by_slot.values())

        return merged_rows, dropped

    def select(
        self,
        rows: list[dict[str, Any]],
        *,
        query: str,
        now: float | None = None,
        review_mode: bool = False,
    ) -> RecallResult:
        """排序、去重并按 Token 预算装箱。

        Args:
            rows: 候选记忆行。
            query: 当前用户消息。
            now: 当前 Unix 秒；None 时取系统时间。

        Returns:
            渲染好的召回结果。
        """
        now = time.time() if now is None else now
        query_tokens = tokenize(query)
        dropped: list[dict[str, Any]] = []

        merged_rows, dropped = self._collapse_slots(rows)
        corpus_stats = _build_corpus_stats(merged_rows)

        # 2) 打分排序；usage 负反馈在 score() 里。
        scored = [
            (
                self.score(
                    row,
                    query_tokens=query_tokens,
                    now=now,
                    corpus_stats=corpus_stats,
                ),
                row,
            )
            for row in merged_rows
        ]
        if review_mode:
            # 年度总结/回顾类问题：把事件记忆从“旧闻”里拉回来，避免只剩画像与固定偏好。
            scored = [
                (
                    max(score, 0.50) if row.get("kind") == "event" else score,
                    row,
                )
                for score, row in scored
            ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        if not review_mode and self.cfg.recall_mmr_lambda > 0 and len(scored) > 1:
            scored = self._mmr_order(scored)
        hits = len(scored)

        selected: list[dict[str, Any]] = []
        score_by_id: dict[int, float] = {}
        tokens_used = 0
        profile_count = 0
        used_ids: set[int] = set()

        for score, row in scored:
            row_id = id(row)
            if len(selected) >= self.cfg.recall_max_items:
                dropped.append(_drop(row, "max_items", score))
                continue
            if not self.cfg.recall_inject_profile and row.get("kind") == "profile":
                dropped.append(_drop(row, "profile_off", score))
                continue
            if (
                row.get("kind") == "profile"
                and profile_count >= self.cfg.recall_max_profile_items
            ):
                dropped.append(_drop(row, "profile_cap", score))
                continue
            if score < self.cfg.recall_min_score and row.get("kind") != "profile":
                dropped.append(_drop(row, "min_score", score))
                continue
            if self._near_duplicate(row, selected):
                dropped.append(_drop(row, "near_dup", score))
                continue
            cost = estimate_tokens(self.format_item(row))
            if tokens_used + cost > self.cfg.recall_max_tokens:
                dropped.append(_drop(row, "budget", score))
                continue
            tokens_used += cost
            selected.append(row)
            score_by_id[row_id] = score
            used_ids.add(row_id)
            if row.get("kind") == "profile":
                profile_count += 1

        explored = self._explore(
            scored,
            selected,
            used_ids=used_ids,
            dropped=dropped,
            now=now,
        )

        if not selected:
            return RecallResult(hits=hits, dropped=dropped)

        lines = [MEMORY_CONTEXT_HEADER]
        lines.extend(self.format_item(row) for row in selected)
        lines.append(MEMORY_CONTEXT_FOOTER)
        text = "\n".join(lines)
        final_scores = [
            round(score_by_id.get(id(row), 0.0), 3) for row in selected
        ]
        return RecallResult(
            rows=selected,
            text=text,
            tokens=estimate_tokens(text),
            scores=final_scores,
            hits=hits,
            dropped=dropped,
            explored=explored,
        )

    def _mmr_order(
        self, scored: list[tuple[float, dict[str, Any]]]
    ) -> list[tuple[float, dict[str, Any]]]:
        """最大边际相关重排：只重排头部候选，预计算 2-gram 避免 O(n²) 超时。"""
        if len(scored) <= 1:
            return list(scored)
        head_size = 48
        head = list(scored[:head_size])
        tail = list(scored[head_size:])
        grams = {
            index: _bigrams(str(row.get("content") or ""))
            for index, (_score, row) in enumerate(head)
        }
        remaining = list(range(len(head)))
        ordered: list[tuple[float, dict[str, Any]]] = []
        chosen: list[set[str]] = []
        lam = max(0.0, min(1.0, float(self.cfg.recall_mmr_lambda)))
        while remaining:
            best_pos = 0
            best_mmr = -1.0
            for pos, index in enumerate(remaining):
                score, _row = head[index]
                gram = grams[index]
                redundancy = 0.0
                for other in chosen:
                    if gram and other:
                        redundancy = max(
                            redundancy, len(gram & other) / min(len(gram), len(other))
                        )
                mmr = score * (1.0 - lam * redundancy)
                if mmr > best_mmr:
                    best_mmr = mmr
                    best_pos = pos
            index = remaining.pop(best_pos)
            ordered.append(head[index])
            chosen.append(grams[index])
        return ordered + tail

    def _near_duplicate(
        self, row: dict[str, Any], selected: list[dict[str, Any]]
    ) -> bool:
        """判断候选是否与已选条目重复（同槽位或内容高度重合）。"""
        content = str(row.get("content") or "")
        kind = str(row.get("kind") or "")
        slot = str(row.get("slot_key") or "")
        for other in selected:
            if (
                slot
                and slot == str(other.get("slot_key") or "")
                and kind == str(other.get("kind") or "")
            ):
                return True
            if _overlap(content, str(other.get("content") or "")) >= NEAR_DUP_THRESHOLD:
                return True
        return False

    def _explore(
        self,
        scored: list[tuple[float, dict[str, Any]]],
        selected: list[dict[str, Any]],
        *,
        used_ids: set[int],
        dropped: list[dict[str, Any]],
        now: float,
    ) -> bool:
        """探索位：入选者全部被注入过时，换入一条从未注入的高分候选。

        2026-12-08 报告问题 1 的「长尾记忆永无出头之日」：只要还有未使用的高分
        候选，就用它替换本轮分数最低的非 profile 条目（仍受预算约束）。
        """
        if not selected:
            return False
        if any(int(row.get("use_count") or 0) == 0 for row in selected):
            return False
        victim_index = -1
        victim_score = 2.0
        for index, row in enumerate(selected):
            if row.get("kind") == "profile":
                continue
            row_id = id(row)
            score = next(
                (value for value, candidate in scored if id(candidate) == row_id),
                0.0,
            )
            if score < victim_score:
                victim_index, victim_score = index, score
        if victim_index < 0:
            return False
        victim = selected[victim_index]
        for score, row in scored:
            if id(row) in used_ids or id(row) == id(victim):
                continue
            if int(row.get("use_count") or 0) > 0:
                continue
            if row.get("kind") == "profile":
                continue
            if score < max(EXPLORE_MIN_SCORE, self.cfg.recall_min_score * 0.5):
                continue
            if self._near_duplicate(row, [item for item in selected if item is not victim]):
                continue
            costs = [estimate_tokens(self.format_item(item)) for item in selected]
            cost_victim = costs[victim_index]
            cost_new = estimate_tokens(self.format_item(row))
            if sum(costs) - cost_victim + cost_new > self.cfg.recall_max_tokens:
                continue
            selected[victim_index] = row
            used_ids.discard(id(victim))
            used_ids.add(id(row))
            dropped.append(_drop(victim, "explore_rotate", victim_score))
            return True
        return False

    @staticmethod
    def format_item(row: dict[str, Any]) -> str:
        """把一条记忆渲染成单行 Prompt 条目。

        Args:
            row: `lt_memories` 行。

        Returns:
            不带换行的列表项。
        """
        label = KIND_LABELS.get(str(row.get("kind")), str(row.get("kind")))
        content = str(row.get("content") or "")[:_MAX_ITEM_CHARS]
        slot = row.get("slot_key")
        body = f"{slot}: {content}" if slot else content
        updated = float(row.get("updated_at") or 0)
        date_text = (
            time.strftime("%Y-%m-%d", time.localtime(updated)) if updated else "unknown"
        )
        return f"- [{label}] {body} (since {date_text})"
