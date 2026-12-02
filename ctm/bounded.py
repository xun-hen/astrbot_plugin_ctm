"""会话级内存字典/集合的容量上限（防长期运行无限增长）。

CTM 按 `session_id` 维护若干进程内缓存（最近消息、上一句回复、话题轨迹、会话开关）。
会话数一多，这些 dict 的 key 就会无限增长；这里给一个统一的淘汰策略：
按插入顺序做简易 LRU（早期会话先被淘汰），对"用户级开关"这种集合用"丢弃任意一个"。
"""

from __future__ import annotations

from collections.abc import MutableMapping, MutableSet
from typing import Any

#: 单个缓存最多保留多少个会话（超出淘汰最早插入的）。
SESSION_CACHE_LIMIT = 512


def bounded_put(
    mapping: MutableMapping[Any, Any],
    key: Any,
    value: Any,
    limit: int = SESSION_CACHE_LIMIT,
) -> None:
    """写入并按插入顺序淘汰最早插入的 key（重复 key 会移到末尾）。

    Args:
        mapping: 目标字典。
        key: 会话键。
        value: 值。
        limit: 上限。
    """
    mapping.pop(key, None)
    mapping[key] = value
    while len(mapping) > limit:
        mapping.pop(next(iter(mapping)))


def bounded_add(
    items: MutableSet[Any],
    value: Any,
    limit: int = SESSION_CACHE_LIMIT,
) -> None:
    """向集合加入元素并保持上限（超限时丢弃任意一个元素）。

    Args:
        items: 目标集合。
        value: 待加入元素。
        limit: 上限。
    """
    if value in items:
        return
    while len(items) >= limit:
        items.discard(next(iter(items)))
    items.add(value)
