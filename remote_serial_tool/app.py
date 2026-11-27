"""QApplication 与主窗口的装配。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.ui.main_window import MainWindow


def build_application(argv: list[str] | None = None) -> tuple[QApplication, MainWindow]:
    """构造 QApplication 与主窗口，不进入事件循环。"""
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("远程串口调试工具")
    window = MainWindow(Config.load())
    return app, window


def run(argv: list[str] | None = None) -> int:
    app, window = build_application(argv)
    window.show()
    return app.exec()
