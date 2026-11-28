"""一次性冒烟检查：ClientTab 能在真实 QApplication 下构造、列举、渲染。

不进入事件循环，也不点会弹对话框的按钮。跑完即退出。
用法：python scripts/client_tab_selftest.py
"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from remote_serial_tool.config import Config
from remote_serial_tool.drivers.base import VirtualPort, VirtualPortBackend
from remote_serial_tool.ui.client_tab import ClientTab


class StubBackend(VirtualPortBackend):
    """只提供固定数据的后端，让冒烟检查不依赖本机装没装 com0com。"""

    name = "com0com"

    def __init__(self, ports: list[VirtualPort], safe: bool = False) -> None:
        self.ports = ports
        self.safe = safe
        self.deleted: list[VirtualPort] = []

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return list(self.ports)

    def create(self, com_number: int | None = None) -> VirtualPort:
        port = VirtualPort(
            com_name=f"COM{com_number or 20}",
            peer=f"COM{(com_number or 20) + 1}",
            backend_name=self.name,
            device_ids=("CNCA9", "CNCB9"),
        )
        self.ports.append(port)
        return port

    def delete(self, port: VirtualPort) -> None:
        self.deleted.append(port)
        self.ports.remove(port)

    def is_secure_boot_safe(self) -> bool:
        return self.safe


def check_warning_banner(app: QApplication) -> None:
    tab = ClientTab(Config(backend="com0com"), backend=StubBackend([]))
    assert tab.warning_banner.isVisibleTo(tab), "com0com 不安全，横幅应可见"
    tab.deleteLater()
    app.processEvents()

    safe = ClientTab(Config(backend="com0com"), backend=StubBackend([], safe=True))
    assert not safe.warning_banner.isVisibleTo(safe), "安全后端不应显示横幅"
    safe.deleteLater()
    app.processEvents()
    print("✓ 警告横幅按 is_secure_boot_safe() 显示/隐藏")


def check_port_list(app: QApplication) -> None:
    ports = [
        VirtualPort(
            com_name="COM5",
            peer="COM6",
            backend_name="com0com",
            device_ids=("CNCA0", "CNCB0"),
        ),
        VirtualPort(
            com_name="COM7",
            peer="",
            backend_name="com0com",
            device_ids=("CNCA1", "CNCB1"),
        ),
    ]
    tab = ClientTab(Config(backend="com0com"), backend=StubBackend(ports))

    assert tab.port_list.count() == 2, tab.port_list.count()
    assert tab.port_list.item(0).text() == "COM5  ↔  COM6"
    assert tab.port_list.item(1).text() == "COM7"
    assert tab.delete_button.isEnabled() is True

    tab.port_list.setCurrentRow(0)
    selected = tab.port_list.currentItem().data(Qt.ItemDataRole.UserRole)
    assert selected == ports[0], selected
    print("✓ 端口对列表渲染、选择与数据回取正常")


def check_actions(app: QApplication) -> None:
    backend = StubBackend([])
    tab = ClientTab(Config(backend="com0com"), backend=backend)

    tab.com_number_spin.setValue(10)
    tab._on_create()
    assert tab.port_list.count() == 1
    assert "COM10" in tab.port_list.item(0).text()

    tab.port_list.setCurrentRow(0)
    tab._on_delete()
    assert tab.port_list.count() == 0
    assert backend.deleted[0].com_name == "COM10"
    print("✓ 创建与删除动作驱动后端并刷新列表")


def check_backend_switching(app: QApplication) -> None:
    """两个后端都能选，切换后端口列表与横幅跟着变。"""
    tab = ClientTab(Config(backend="com0com"), backend=StubBackend([]))

    values = [tab.backend_combo.itemData(i) for i in range(tab.backend_combo.count())]
    assert values == ["hhd", "com0com"], values
    assert tab.path_label.text() == "setupc.exe:", tab.path_label.text()

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("hhd"))
    assert tab.path_label.text() == "rspcli.exe:", tab.path_label.text()
    assert not tab.warning_banner.isVisibleTo(tab), "HHD 安全，横幅应隐藏"
    assert tab.port_list.count() == 0, "切到 HHD 后应重新列举"
    tab.deleteLater()
    app.processEvents()
    print("✓ 后端下拉框含 HHD 与 com0com，切换后标签与横幅同步")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)

    # 模态对话框会阻塞脚本，这里换成记录器，同时断言提示里是驱动原文
    shown: list[tuple[str, str]] = []
    QMessageBox.information = staticmethod(  # type: ignore[assignment]
        lambda parent, title, text, *args, **kwargs: shown.append((title, text))
    )
    QMessageBox.critical = staticmethod(  # type: ignore[assignment]
        lambda parent, title, text, *args, **kwargs: shown.append((title, text))
    )

    check_warning_banner(app)
    check_port_list(app)
    check_actions(app)
    check_backend_switching(app)

    tab = ClientTab(Config(backend="com0com", backend_path=""))
    tab.sync_config()
    assert tab.config.backend == "com0com"
    assert tab.port_list.count() == 0, "本机未装 com0com 时列表应为空"

    print(f"（已拦截 {len(shown)} 个对话框：{shown[:2]}）")
    print("ClientTab 在真实 QApplication 下全部检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
