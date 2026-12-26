"""时间格式小工具（纯标准库）。"""

from __future__ import annotations


def parse_hhmm(text: str) -> int | None:
    """把 `HH:MM` 解析成当天分钟数；非法返回 None。"""
    try:
        hour_text, minute_text = str(text).strip().split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except (ValueError, AttributeError):
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None
