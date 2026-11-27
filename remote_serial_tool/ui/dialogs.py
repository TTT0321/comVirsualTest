"""两个 Tab 共用的提示对话框。

提示在两个 Tab 里行为必须一致：非模态、不挡操作、关闭即销毁。

**不要**用 `QMessageBox.information/critical/warning` 这几个静态方法——
它们是模态阻塞调用，会一直等到用户点「确定」才返回。测试里没有用户去
点，整轮测试就卡在那一行；工具里也会把主界面挡住，用户没法继续操作。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget


def show_nonmodal(
    parent: QWidget,
    title: str,
    message: str,
    *,
    icon: QMessageBox.Icon = QMessageBox.Icon.Warning,
) -> QMessageBox:
    """非模态提示框。立刻返回，不阻塞调用方。"""
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(message)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.open()
    return box


def warn_nonmodal(parent: QWidget, title: str, message: str) -> None:
    """错误提示。非模态弹窗，避免挡住用户继续操作。"""
    show_nonmodal(parent, title, message, icon=QMessageBox.Icon.Warning)


def info_nonmodal(parent: QWidget, title: str, message: str) -> None:
    """成功/信息提示。同样非模态——成功提示更没必要挡住用户。"""
    show_nonmodal(parent, title, message, icon=QMessageBox.Icon.Information)
