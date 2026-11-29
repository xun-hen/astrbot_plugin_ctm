"""适配器公共支撑：在 AstrBot 里按名字找到已加载的插件实例，并"尽力调用"其公开方法。

外部适配器（living_memory / memory_companion）不 import 对方插件，也不假设对方一定
加载了；这里只做两件事：

1. `find_star_plugin()`：遍历 `context.get_all_stars()` / `star_map` 找到目标实例；
2. `call_first()`：在一组候选方法名里找第一个可调用的，兼容同步/异步。

任何失败都抛 `AdapterUnavailable`，由工厂决定是否回退 SQLite。
"""

from __future__ import annotations

import inspect
from typing import Any, Iterable

from .base import AdapterUnavailable


def _name_set(meta: Any) -> set[str]:
    return {
        str(getattr(meta, "name", "") or "").lower(),
        str(getattr(meta, "root_dir_name", "") or "").lower(),
        str(getattr(meta, "module_path", "") or "").lower(),
    } - {""}


def find_star_plugin(context: Any, names: Iterable[str]) -> Any | None:
    """按插件名查找已加载的插件实例或模块。

    Args:
        context: AstrBot `Context`；None 时返回 None。
        names: 目标插件名候选（小写比较，命中 `name` / `root_dir_name` / `module_path`）。

    Returns:
        激活的插件实例（优先）或模块；找不到返回 None。绝不抛异常。
    """
    wanted = {str(name).lower() for name in names if name}
    if not wanted:
        return None

    def _match(meta: Any) -> bool:
        return bool(_name_set(meta) & wanted)

    # 1) 公开接口：context.get_all_stars()
    try:
        stars = context.get_all_stars() if context is not None else None
    except Exception:  # noqa: BLE001
        stars = None
    for meta in stars or []:
        if not _match(meta) or not getattr(meta, "activated", True):
            continue
        instance = getattr(meta, "star_cls", None)
        if instance is not None:
            return instance
        module = getattr(meta, "module", None)
        if module is not None:
            return module

    # 2) 兜底：框架全局 star_map（不同版本路径可能不同）
    try:
        from astrbot.core.star.star import star_map  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        star_map = None
    try:
        for meta in (star_map or {}).values():
            if not _match(meta) or not getattr(meta, "activated", True):
                continue
            return getattr(meta, "star_cls", None) or getattr(meta, "module", None)
    except Exception:  # noqa: BLE001
        pass
    return None


def _accepts(method: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
    """判断方法签名是否接受这组参数（取不到签名时按"接受"处理）。"""
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return True
    try:
        signature.bind(*args, **kwargs)
        return True
    except TypeError:
        return False


async def call_first(target: Any, names: Iterable[str], *args: Any, **kwargs: Any) -> Any:
    """在 target 上按候选方法名依次尝试调用（兼容同步/异步）。

    候选方法先用 `inspect.signature().bind()` 判断参数是否匹配，再真正调用；
    这样方法**内部**抛出的 `TypeError` 会被当成真实错误上报，而不是被误判成
    "签名不符"而静默跳到下一个候选名（v0.8.0-preview.2 修正）。

    Args:
        target: 插件实例或模块。
        names: 候选方法名。
        *args: 位置参数。
        **kwargs: 关键字参数。

    Returns:
        方法返回值。

    Raises:
        AdapterUnavailable: 没有可用方法，或调用抛异常。
    """
    for name in names:
        method = getattr(target, name, None)
        if not callable(method):
            continue
        if not _accepts(method, args, kwargs):
            continue
        try:
            result = method(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:  # noqa: BLE001
            raise AdapterUnavailable(f"{name} 调用失败：{exc}") from exc
    raise AdapterUnavailable(f"找不到可用方法：{list(names)}")


def as_text(value: Any) -> str:
    """把外部返回值尽力转成文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(as_text(item) for item in value if item is not None)
    if isinstance(value, dict):
        for key in ("content", "text", "memory", "summary", "result"):
            if key in value:
                return as_text(value[key])
        return str(value)
    return str(value)


def iter_items(value: Any) -> list[Any]:
    """把外部返回值尽力转成条目列表。"""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        for key in ("items", "results", "memories", "data"):
            if isinstance(value.get(key), list):
                return list(value[key])
        return [value]
    return [value]


def build_recall_items(raw: Any, limit: int) -> list[Any]:
    """把外部记忆结果映射成 `RecallItem`（score 置 0，由 CTM 重排）。

    Args:
        raw: 外部后端返回值（字符串 / dict / 列表）。
        limit: 条数上限。

    Returns:
        `RecallItem` 列表。
    """
    from ..enums import MemoryType
    from ..memory_store import RecallItem

    items: list[RecallItem] = []
    for index, entry in enumerate(iter_items(raw)[: max(1, int(limit))]):
        if isinstance(entry, dict):
            try:
                memory_id = int(entry.get("id")) if str(entry.get("id", "")).strip() else -(index + 1)
            except (TypeError, ValueError):
                memory_id = -(index + 1)
            type_raw = str(entry.get("type") or "summary")
            try:
                memory_type = MemoryType(type_raw)
            except ValueError:
                memory_type = MemoryType.SUMMARY
            content = as_text(entry)
            try:
                salience = float(entry.get("emotional_salience") or 0.0)
            except (TypeError, ValueError):
                salience = 0.0
        else:
            memory_id = -(index + 1)
            memory_type = MemoryType.SUMMARY
            content = as_text(entry)
            salience = 0.0
        if not content.strip():
            continue
        items.append(
            RecallItem(
                memory_id=memory_id,
                memory_type=memory_type,
                content=content,
                score=0.0,
                relevance=0.0,
                salience=salience,
                recency=0.0,
                usage=0.0,
                reason="adapter",
            )
        )
    return items

