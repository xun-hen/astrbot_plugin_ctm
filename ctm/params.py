"""共享的轻量参数解析（页面 API 与命令层共用）。"""

from __future__ import annotations

from typing import Any


def as_id(value: Any) -> str:
    """把参数归一化成去首尾空白的字符串；None 返回空串。"""
    if value is None:
        return ""
    return str(value).strip()


def parse_int_in_range(
    raw: Any,
    *,
    default: int,
    low: int,
    high: int,
    strict: bool = False,
    error_message: str = "value must be an integer",
) -> int:
    """解析整数并夹紧到 [low, high]。

    Args:
        raw: 原始参数；None/空串返回 default。
        default: 缺省值。
        low/high: 闭区间边界。
        strict: True 时非法整数抛 ValueError（页面 API 旧行为）；
            False 时回退 default（命令层旧行为）。
        error_message: strict 模式下的错误文案。
    """
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        if strict:
            raise ValueError(error_message) from exc
        return default
    return max(low, min(high, value))
