"""进程内运行期作用域对象（R8-B）。

`ActivePluginSlot` 把 ``_ACTIVE_PLUGIN`` 的读写收敛到一个可测试的对象；
`main.py` 继续保留 ``_ACTIVE_PLUGIN`` 变量作为外部兼容镜像。
"""

from __future__ import annotations

from typing import Any


class ActivePluginSlot:
    """保存当前活跃插件实例；保持“最后写入者生效”的原有语义。"""

    def __init__(self) -> None:
        self._plugin: Any = None

    def get(self) -> Any:
        return self._plugin

    def activate(self, plugin: Any) -> None:
        self._plugin = plugin

    def deactivate(self, plugin: Any) -> None:
        if self._plugin is plugin:
            self._plugin = None


#: 默认进程级槽位；未来可按宿主 context 创建独立槽位。
default_active_plugin_slot = ActivePluginSlot()
