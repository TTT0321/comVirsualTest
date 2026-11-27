"""包骨架可导入、入口可调用。不构造任何 widget（UI 不做自动化测试）。"""

import importlib


def test_package_modules_are_importable():
    for name in (
        "remote_serial_tool",
        "remote_serial_tool.app",
        "remote_serial_tool.config",
        "remote_serial_tool.__main__",
        "remote_serial_tool.core.observer",
        "remote_serial_tool.ui.main_window",
        "remote_serial_tool.ui.log_view",
    ):
        assert importlib.import_module(name) is not None


def test_entry_point_exposes_run():
    from remote_serial_tool import app

    assert callable(app.run)
