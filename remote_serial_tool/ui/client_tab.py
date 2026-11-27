"""客户端 Tab（本地电脑）：连接远程 TCP、创建并占用虚拟串口对的一端。

本票只立骨架；驱动后端、隧道与注入面板随后续票实现。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from remote_serial_tool.config import Config


class ClientTab(QWidget):
    """客户端角色的界面容器。"""

    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.setLayout(QVBoxLayout(self))
