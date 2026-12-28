"""兼容门面：实现已迁到 `ctm.core.injection`（新代码请从 core 导入）。"""

from __future__ import annotations

from .core import injection as _impl
from .core.injection import *  # noqa: F401,F403


def __getattr__(name: str):
    return getattr(_impl, name)
