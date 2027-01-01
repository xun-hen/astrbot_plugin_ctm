"""可选接入 `astrbot_plugin_qzone`（Zhalstar）：检测插件与其公开 QzoneApi。"""

from __future__ import annotations

from typing import Any


def find_qzone_plugin() -> tuple[Any, Any] | None:
    """返回已激活的 QQ空间插件实例和它的 `qzone_api`；没有则 None。"""
    try:
        from astrbot.core.star.star import star_map
    except Exception:  # noqa: BLE001 - 非 AstrBot 环境/版本差异
        return None
    try:
        metas = list(star_map.values())
    except Exception:  # noqa: BLE001
        return None
    for meta in metas:
        if not getattr(meta, "activated", True):
            continue
        star = getattr(meta, "star_cls", None)
        if star is None:
            continue
        api = getattr(star, "qzone_api", None)
        if api is None or not callable(getattr(api, "publish", None)):
            continue
        return star, api
    return None


def qzone_available() -> bool:
    return find_qzone_plugin() is not None


async def publish_qzone_text(
    text: str, images: list[str] | None = None
) -> dict[str, Any]:
    """通过 QQ空间插件公开的 `qzone_api.publish` 发布一条说说。"""
    found = find_qzone_plugin()
    if found is None:
        return {"ok": False, "error": "qzone_plugin_not_loaded"}
    star, api = found
    client = None
    cfg = getattr(star, "cfg", None)
    get_client = getattr(cfg, "get_client", None)
    if callable(get_client):
        try:
            client = get_client()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"qzone_client:{exc}"}
    else:
        service = getattr(star, "service", None)
        service_cfg = getattr(service, "cfg", None)
        get_client = getattr(service_cfg, "get_client", None)
        if callable(get_client):
            try:
                client = get_client()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"qzone_client:{exc}"}
    if client is None:
        return {"ok": False, "error": "qzone_client_missing"}
    try:
        tid = await api.publish(
            text=str(text or ""), images=list(images or []), client=client
        )
        return {"ok": True, "tid": str(tid or "")}
    except Exception as exc:  # noqa: BLE001 - 由调用方决定是否降级
        return {"ok": False, "error": str(exc)}
