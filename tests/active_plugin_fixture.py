"""测试隔离夹具：显式保存/恢复模块级 _ACTIVE_PLUGIN。

仅测试使用；不改变生产代码的 active 语义。
"""

from __future__ import annotations


class ActivePluginIsolationMixin:
    """在每个测试前后保存并恢复 active 指针，避免插件实例全局状态泄漏。"""

    def setUp(self) -> None:
        super().setUp()
        self._active_plugin_module = None
        self._active_plugin_saved = None
        try:
            import astrbot_plugin_ctm.main as plugin_main
        except Exception:  # noqa: BLE001 - 纯标准库环境没有 AstrBot
            return
        self._active_plugin_module = plugin_main
        self._active_plugin_saved = plugin_main.active_plugin()

    def tearDown(self) -> None:
        module = getattr(self, "_active_plugin_module", None)
        if module is not None:
            module._set_active_plugin(  # noqa: SLF001 - 测试恢复
                getattr(self, "_active_plugin_saved", None)
            )
        super().tearDown()
