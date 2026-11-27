"""服务端 Tab（实验室电脑）：选择物理串口、配置串口参数、监听 TCP。

本票只立骨架；串口打开、TCP 监听与双向中继随隧道票实现。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from remote_serial_tool.config import Config


class ServerTab(QWidget):
    """服务端角色的界面容器。"""

    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.setLayout(QVBoxLayout(self))
