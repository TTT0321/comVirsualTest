"""关于对话框：Qt 使用声明、LGPL-3.0 全文入口、用户替换 Qt 库的权利。

LGPL-3.0 合规的可见部分全在这里。声明文本由 `about_notice_text()` 生成，
与对话框分离——文本是可测的行为，对话框只是外壳。
"""

from __future__ import annotations

from PySide6 import __version__ as _PYSIDE_VERSION

QT_SOURCE_URL = "https://download.qt.io/official_releases/QtForPython/"
QT_PROJECT_URL = "https://www.qt.io/"

# Qt 库文件与可执行文件同目录、未做静态链接——这是 LGPL 4(d)(1) 的前提，
# 也是声明里要告诉用户的替换方法所依赖的事实。
REPLACEABLE_LIBRARIES = ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll")


def running_qt_version() -> str:
    """运行中的 Qt 版本。PySide6 的版本号与 Qt 版本号一致。"""
    from PySide6.QtCore import qVersion

    return qVersion()


def running_pyside_version() -> str:
    """运行中的 PySide6 版本。"""
    return _PYSIDE_VERSION


def about_notice_text(*, qt_version: str, pyside_version: str) -> str:
    """关于对话框的正文。

    三件事必须写明：Qt 的版本、Qt 以 LGPL-3.0 分发、用户有权替换 Qt 库
    并附上怎么替换。只写「有权」而不写替换方式等于没给这项权利。
    """
    libraries = "、".join(REPLACEABLE_LIBRARIES)
    return f"""远程串口调试工具

本程序使用 Qt（通过 PySide6 绑定）构建用户界面。

Qt 版本：{qt_version}
PySide6 版本：{pyside_version}
许可证：GNU Lesser General Public License v3.0（LGPL-3.0）

Qt 以 LGPL-3.0 分发。本程序以动态链接方式使用 Qt：Qt 的库文件
（{libraries} 等）与本程序的可执行文件分开放置在同一目录下，
未做静态链接，也未修改 Qt 本身。

您有权替换本程序附带的 Qt 库：
  1. 从 {QT_SOURCE_URL} 获取与上述版本兼容的 Qt / PySide6 库；
  2. 用新库文件覆盖本程序目录下同名的 Qt6*.dll 与 PySide6 的 .pyd 文件；
  3. 重新启动本程序即可。本程序不会校验这些文件的签名或哈希。

Qt 源码可从 {QT_PROJECT_URL} 与 {QT_SOURCE_URL} 获取。
LGPL-3.0 与 GPL-3.0 全文见程序目录下的 LICENSES\\LGPL-3.0.txt 与
LICENSES\\GPL-3.0.txt。
"""


class AboutDialog:
    """关于对话框。

    内部 QDialog 延迟构造，且不继承 QDialog——这样导入本模块不需要
    QApplication，测试也能只测文本而不进事件循环。
    """

    def __init__(self, parent=None, *, qt_version: str | None = None,
                 pyside_version: str | None = None) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QLabel,
            QPlainTextEdit,
            QVBoxLayout,
        )

        self._text = about_notice_text(
            qt_version=qt_version if qt_version is not None else running_qt_version(),
            pyside_version=(
                pyside_version if pyside_version is not None else running_pyside_version()
            ),
        )

        self.dialog = QDialog(parent)
        self.dialog.setWindowTitle("关于 远程串口调试工具")
        self.dialog.resize(640, 520)

        layout = QVBoxLayout(self.dialog)
        heading = QLabel("远程串口调试工具")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)

        body = QPlainTextEdit(self._text)
        body.setReadOnly(True)
        # 声明要能被选中复制——用户投诉许可问题时得拿得到文本
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(body, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.dialog.reject)
        buttons.clicked.connect(self.dialog.accept)
        layout.addWidget(buttons)

    def notice_text(self) -> str:
        return self._text

    def exec(self) -> int:
        return self.dialog.exec()

    def deleteLater(self) -> None:  # noqa: N802 - 与 Qt 命名保持一致
        self.dialog.deleteLater()


def show_about(parent=None) -> None:
    """打开关于对话框（模态）。"""
    AboutDialog(parent).exec()
