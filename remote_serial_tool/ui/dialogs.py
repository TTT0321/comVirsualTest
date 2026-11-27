"""两个 Tab 共用的提示对话框。

错误提示在两个 Tab 里行为必须一致：非模态、不挡操作、关闭即销毁。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget


def warn_nonmodal(parent: QWidget, title: str, message: str) -> None:
    """错误提示。非模态弹窗，避免挡住用户继续操作。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(message)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.open()
