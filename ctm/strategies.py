"""策略可视化（M4）：把 `turn_logs.decision_json` 聚合成只读视图。

纯函数、无 I/O：输入是 `Store.recent_turn_logs()` 的行，输出给页面/API 的
JSON 结构。`/strategies` 关注「判定来源分布 / 相似度分桶 / 最近原因链」，
`/relation` 关注张力时间序列（来自 decision_json.relationship）。
"""

from __future__ import annotations

import json
from typing import Any

#: 相似度分桶边界（左闭右开，最后一桶含 1.0）。
SIM_BUCKETS = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def decode_decision(raw: Any) -> dict[str, Any]:
    """容错解析 decision_json。"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(str(raw))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _bucket_label(index: int) -> str:
    low = SIM_BUCKETS[index]
    high = SIM_BUCKETS[index + 1] if index + 1 < len(SIM_BUCKETS) else 1.0
    return f"{low:.1f}-{high:.1f}"


def summarize_strategies(
    rows: list[dict[str, Any]], *, recent_limit: int = 20
) -> dict[str, Any]:
    """汇总判定来源、相似度分桶与最近原因链。"""
    sources: dict[str, int] = {}
    verdicts: dict[str, int] = {}
    buckets = [0 for _ in range(len(SIM_BUCKETS) - 1)]
    recent: list[dict[str, Any]] = []

    for row in rows or []:
        decision = decode_decision(row.get("decision_json"))
        source = str(decision.get("judge_source") or "") or "unknown"
        verdict = str(decision.get("judge_verdict") or "") or "none"
        sources[source] = sources.get(source, 0) + 1
        verdicts[verdict] = verdicts.get(verdict, 0) + 1
        similarity = decision.get("judge_similarity")
        try:
            value = float(similarity) if similarity is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        value = max(0.0, min(1.0, value))
        # 没有判定记录的轮次（指令/兜底/坏 JSON）不参与相似度分布，避免把
        # "无数据"混进 0.0-0.2 桶。
        if decision.get("judge_verdict"):
            for index in range(len(buckets)):
                high = SIM_BUCKETS[index + 1]
                if value < high or index == len(buckets) - 1:
                    buckets[index] += 1
                    break
        if decision and len(recent) < recent_limit:
            character = decision.get("character")
            expression = decision.get("expression")
            recent.append(
                {
                    "turn_id": str(row.get("turn_id") or "")[:12],
                    "session": str(row.get("session_id") or ""),
                    "at": float(row.get("created_at") or 0.0),
                    "action": str(decision.get("topic_action") or ""),
                    "persona": str(decision.get("persona_mode") or ""),
                    "verdict": verdict,
                    "source": source,
                    "similarity": round(value, 3),
                    "reason": str(decision.get("judge_reason") or "")[:120],
                    "character": character if isinstance(character, dict) else None,
                    "expression": expression if isinstance(expression, dict) else None,
                }
            )

    return {
        "total": len(rows or []),
        "sources": sources,
        "verdicts": verdicts,
        "similarity_buckets": [
            {"label": _bucket_label(index), "count": count}
            for index, count in enumerate(buckets)
        ],
        "recent": recent,
    }


def relation_series(
    rows: list[dict[str, Any]],
    *,
    session_id: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """从 decision_json.relationship 抽取张力/亲密度时间序列。"""
    series: list[dict[str, Any]] = []
    for row in rows or []:
        if session_id and str(row.get("session_id") or "") != session_id:
            continue
        decision = decode_decision(row.get("decision_json"))
        relationship = decision.get("relationship")
        if not isinstance(relationship, dict):
            continue
        try:
            tension = float(relationship.get("tension") or 0.0)
            intimacy = float(relationship.get("intimacy") or 0.0)
        except (TypeError, ValueError):
            continue
        series.append(
            {
                "session": str(row.get("session_id") or ""),
                "turn_id": str(row.get("turn_id") or "")[:12],
                "at": float(row.get("created_at") or 0.0),
                "tension": round(max(0.0, min(1.0, tension)), 3),
                "intimacy": round(max(0.0, min(1.0, intimacy)), 3),
            }
        )
    series.sort(key=lambda item: item["at"])
    return series[-max(1, limit) :]
