"""主窗口：QTabWidget，两个 Tab —— 服务端 / 客户端。

本票只立骨架，两个 Tab 的内容随后续票填充。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMainWindow, QTabWidget

from remote_serial_tool.config import Config
from remote_serial_tool.ui import about as about_module
from remote_serial_tool.ui.client_tab import ClientTab
from remote_serial_tool.ui.server_tab import ServerTab


class MainWindow(QMainWindow):
    """工具的顶层窗口。关闭时保存配置，保证重启后参数保留。"""

    def __init__(self, config: Config | None = None, parent=None) -> None:
        super().__init__(parent)
        self.config = config if config is not None else Config()
        self.setWindowTitle("远程串口调试工具")
        self.resize(1000, 720)

        # 「关于」放在帮助菜单：LGPL 要求声明对用户可见，而不是埋在文件里
        self.about_action = QAction("关于(&A)", self)
        self.about_action.triggered.connect(self.show_about)
        self.menuBar().addMenu("帮助(&H)").addAction(self.about_action)

        self.tabs = QTabWidget(self)
        self.server_tab = ServerTab(self.config, self)
        self.client_tab = ClientTab(self.config, self)
        self.tabs.addTab(self.server_tab, "服务端")
        self.tabs.addTab(self.client_tab, "客户端")
        self.setCentralWidget(self.tabs)

    def show_about(self) -> None:
        about_module.show_about(self)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名约定
        try:
            # 先把界面上的选择写回配置，再落盘——否则改过的后端/路径会丢
            self.client_tab.sync_config()
            # 两个 Tab 都要停掉：服务端有串口/socket/定时器，客户端还有隧道、
            # TCP 连接与重连定时器。漏掉任一个都会留下孤儿线程。
            self.server_tab.shutdown()
            self.client_tab.shutdown()
            self.config.save()
        finally:
            super().closeEvent(event)
