"""M6 · 平台能力探测（无平台分支）。

只从**消息事件本身**推断本轮能力，不做 ``if platform == ...`` 分支：

* 本次消息是否带文本 / 图片 / 文件 / 引用；
* 媒体条数（交给聚合决定是否使用媒体窗口）；
* 平台名（取自 ``unified_msg_origin`` 的第一段，仅用于展示/诊断）。

发送侧能力（能否主动发图片/文件）由 AstrBot 平台适配器决定，CTM 不猜测；
``docs/PLATFORMS.md`` 记录实测矩阵，未实测的平台标注为「依赖适配器」。

线程模型：纯同步函数，在事件循环内调用，无 I/O。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .perception import component_type, is_sticker, media_components

IMAGE_TYPES = frozenset({"image"})
FILE_TYPES = frozenset({"file"})
QUOTE_TYPES = frozenset({"reply", "quote"})
TEXT_TYPES = frozenset({"plain", "text"})


@dataclass(frozen=True)
class PlatformCapabilities:
    """单条消息反映出的平台能力快照。"""

    platform: str
    has_text: bool
    image_count: int
    file_count: int
    quote: bool
    media_count: int
    component_types: tuple[str, ...]

    @property
    def uses_media_window(self) -> bool:
        """只有真的带媒体时才需要媒体聚合窗口，避免空转。"""
        return self.media_count > 0

    def to_dict(self) -> dict[str, Any]:
        """导出为可 JSON 序列化的字典（页面/接口用）。"""
        return {
            "platform": self.platform,
            "has_text": self.has_text,
            "image_count": self.image_count,
            "file_count": self.file_count,
            "quote": self.quote,
            "media_count": self.media_count,
            "uses_media_window": self.uses_media_window,
            "component_types": list(self.component_types),
        }


def _message_components(event: Any) -> list[Any]:
    """取出事件消息链（列表）；取不到返回空列表。"""
    message_obj = getattr(event, "message_obj", None)
    components = getattr(message_obj, "message", None)
    return components if isinstance(components, list) else []


def platform_name(event: Any) -> str:
    """从 ``unified_msg_origin`` 第一段取平台名；取不到返回 ``unknown``。"""
    session = str(getattr(event, "unified_msg_origin", "") or "")
    head = session.split(":", 1)[0].strip()
    return head or "unknown"


def detect(event: Any) -> PlatformCapabilities:
    """探测一条消息事件的能力。

    Args:
        event: AstrBot 消息事件或测试替身（需有 ``message_obj.message``
            与 ``unified_msg_origin``；缺失时按空消息处理）。

    Returns:
        `PlatformCapabilities`。``media_count`` 与 `perception.media_components`
        保持一致（表情包不计入媒体）。
    """
    components = _message_components(event)
    types: list[str] = []
    image_count = 0
    file_count = 0
    quote = False
    has_text = False
    for component in components:
        kind = component_type(component)
        types.append(kind)
        if kind in IMAGE_TYPES:
            if not is_sticker(component):
                image_count += 1
        elif kind in FILE_TYPES:
            file_count += 1
        elif kind in QUOTE_TYPES:
            quote = True
        elif kind in TEXT_TYPES:
            has_text = True
    # media_components 已处理表情包/媒体口径，直接复用避免两套规则漂移。
    media = media_components(event)
    return PlatformCapabilities(
        platform=platform_name(event),
        has_text=has_text,
        image_count=image_count,
        file_count=file_count,
        quote=quote,
        media_count=len(media),
        component_types=tuple(types),
    )


#: 文档/页面用的平台矩阵（不是运行期分支）；实测状态以 docs/PLATFORMS.md 为准。
PLATFORM_MATRIX: tuple[dict[str, Any], ...] = (
    {
        "platform": "aiocqhttp",
        "label": "QQ（aiocqhttp / NapCat）",
        "text": "实测",
        "image": "实测",
        "quote": "实测",
        "file": "实测",
        "proactive_send": "支持（回原会话）",
    },
    {
        "platform": "qq_official",
        "label": "QQ 官方机器人",
        "text": "适配器支持",
        "image": "适配器支持",
        "quote": "适配器支持",
        "file": "视适配器",
        "proactive_send": "视主动消息权限",
    },
    {
        "platform": "telegram",
        "label": "Telegram",
        "text": "适配器支持",
        "image": "适配器支持",
        "quote": "适配器支持",
        "file": "适配器支持",
        "proactive_send": "支持（回原会话）",
    },
)


def matrix() -> list[dict[str, Any]]:
    """返回平台矩阵的副本，避免调用方修改全局常量。"""
    return [dict(row) for row in PLATFORM_MATRIX]
