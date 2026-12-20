"""M5 · 拓展注册机制（P3）。

两条只读扩展点，供宿主插件在不修改 CTM 的前提下扩展能力：

* ``register_candidate_source(fn)``：向主动关怀增加候选来源；
* ``register_expression_modifier(fn)``：微调本轮表达意图。

设计约束（见 ``docs/EXTENDING.md``）：

* **纯函数**：不得做 I/O、不得 ``await``、不得阻塞；在事件循环里同步调用；
* **失败隔离**：单个拓展抛异常只记 WARN，不影响内置候选/表达与其它拓展；
* **未注册时零行为**：注册表为空时与 M2/M3 默认行为逐字节一致；
* **只读**：拓展拿到的是快照，不允许写库或改 CTM 状态；
* 线程模型：同一事件循环内串行调用，注册/注销请在插件初始化阶段完成。

本模块只依赖标准库，便于单测与平台无关。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

#: 单次扫描每个来源最多接收的候选数，防止拓展刷爆候选池。
MAX_CANDIDATES_PER_SOURCE = 50
#: 单条候选的字段长度上限（与内置候选保持一致）。
MAX_HINT_CHARS = 80

CandidateSource = Callable[[Mapping[str, Any]], Iterable[Mapping[str, Any]]]
ExpressionModifier = Callable[
    [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any] | None
]

_candidate_sources: list[CandidateSource] = []
_expression_modifiers: list[ExpressionModifier] = []
_frozen = False


def register_candidate_source(fn: CandidateSource) -> CandidateSource:
    """注册一个主动候选来源。

    Args:
        fn: ``fn(context) -> Iterable[Mapping]``。``context`` 是只读快照，
            含 ``now`` / ``relationships`` / ``tasks`` / ``sources``。
            每个 mapping 至少包含 ``session_id``、``kind``、``content_hint``；
            可选 ``persona_key`` / ``confidence`` / ``reason``。

    Returns:
        原函数，便于当装饰器使用。

    Raises:
        TypeError: 传入不可调用对象，或注册表已冻结。
        RuntimeError: 注册表已冻结（插件已启动）。
    """
    if not callable(fn):
        raise TypeError("candidate source must be callable")
    if _frozen:
        raise RuntimeError("registry is frozen; register during plugin init")
    if fn not in _candidate_sources:
        _candidate_sources.append(fn)
    return fn


def register_expression_modifier(fn: ExpressionModifier) -> ExpressionModifier:
    """注册一个表达意图微调器。

    Args:
        fn: ``fn(expression, context) -> Mapping | None``。返回的 mapping 可含
            ``segment`` / ``soften`` / ``emoji_intent`` / ``reason``；``None`` 表示不修改。

    Returns:
        原函数，便于当装饰器使用。

    Raises:
        TypeError: 传入不可调用对象。
        RuntimeError: 注册表已冻结。
    """
    if not callable(fn):
        raise TypeError("expression modifier must be callable")
    if _frozen:
        raise RuntimeError("registry is frozen; register during plugin init")
    if fn not in _expression_modifiers:
        _expression_modifiers.append(fn)
    return fn


def unregister_all() -> None:
    """清空两条注册表（测试/卸载插件用；不会解冻）。"""
    _candidate_sources.clear()
    _expression_modifiers.clear()


def freeze() -> None:
    """冻结注册表：进入运行期后不再接受新注册，避免热路径竞态。"""
    global _frozen
    _frozen = True


def unfreeze() -> None:
    """解冻（仅测试用）。"""
    global _frozen
    _frozen = False


def is_frozen() -> bool:
    """返回注册表是否已冻结。"""
    return _frozen


def registered_counts() -> dict[str, int]:
    """返回 ``{"candidates": n, "modifiers": n}``，供自检/日志展示。"""
    return {
        "candidates": len(_candidate_sources),
        "modifiers": len(_expression_modifiers),
    }


def collect_candidates(context: Mapping[str, Any]) -> list[dict[str, Any]]:
    """串行调用所有候选来源，返回规范化后的候选列表。

    单个来源抛异常/返回非法值只记 WARN 并跳过该来源，不影响其它来源。
    """
    results: list[dict[str, Any]] = []
    for fn in list(_candidate_sources):
        try:
            raw = fn(context)
        except Exception as exc:  # noqa: BLE001 - 单拓展失败不影响主链路
            logger.warning(
                "CTM candidate source %r failed: %s",
                getattr(fn, "__qualname__", fn),
                exc,
            )
            continue
        if raw is None:
            continue
        try:
            items = list(raw)
        except TypeError:
            logger.warning(
                "CTM candidate source %r did not return an iterable",
                getattr(fn, "__qualname__", fn),
            )
            continue
        for item in items[:MAX_CANDIDATES_PER_SOURCE]:
            normalized = _normalize_candidate(item)
            if normalized is not None:
                results.append(normalized)
    return results


def _normalize_candidate(item: Any) -> dict[str, Any] | None:
    """校验并截断一条拓展候选；非法时返回 None。"""
    if not isinstance(item, Mapping):
        return None
    session_id = str(item.get("session_id") or "").strip()
    kind = str(item.get("kind") or "").strip()
    hint = str(item.get("content_hint") or "").strip()
    if not session_id or not kind or not hint:
        return None
    try:
        confidence = float(item.get("confidence", 0.6))
    except (TypeError, ValueError):
        confidence = 0.6
    confidence = max(0.0, min(1.0, confidence))
    persona_key = str(item.get("persona_key") or "").strip()
    reason = str(item.get("reason") or "extension").strip()
    return {
        "session_id": session_id,
        "kind": kind[:32],
        "content_hint": hint[:MAX_HINT_CHARS],
        "confidence": confidence,
        "persona_key": persona_key,
        "reason": reason[:120],
    }


def apply_expression_modifiers(
    expression: Mapping[str, Any], context: Mapping[str, Any]
) -> dict[str, Any]:
    """依次应用表达微调器，返回新的表达字典。

    只接受四个已知键；非法类型忽略，异常来源只记 WARN。
    """
    result = dict(expression)
    for fn in list(_expression_modifiers):
        try:
            override = fn(result, context)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "CTM expression modifier %r failed: %s",
                getattr(fn, "__qualname__", fn),
                exc,
            )
            continue
        if not isinstance(override, Mapping):
            continue
        if "segment" in override:
            result["segment"] = bool(override["segment"])
        if "soften" in override:
            result["soften"] = bool(override["soften"])
        if "emoji_intent" in override:
            value = override["emoji_intent"]
            if isinstance(value, str):
                result["emoji_intent"] = value[:32]
        if "reason" in override:
            extra = str(override["reason"] or "").strip()
            if extra:
                base = str(result.get("reason") or "").strip()
                result["reason"] = f"{base}；{extra}" if base else extra
    return result
