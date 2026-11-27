"""客户端 Tab 的错误展示：失败时给的是驱动原文，不是通用错误。

UI 整体按 spec 走手工验收，这里只钉住一个容易退化的行为——驱动报错
必须原样到达用户眼前。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication, QMessageBox

from remote_serial_tool.config import Config
from remote_serial_tool.drivers.base import DriverError, VirtualPort, VirtualPortBackend
from remote_serial_tool.ui.client_tab import ClientTab

RAW = "setupc: 删除失败 —— 设备 CNCA1 正在被进程 4321 占用。"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialogs(monkeypatch):
    """拦下模态对话框，收集 (标题, 正文)。"""
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda parent, title, text, *a, **k: shown.append((title, text))),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda parent, title, text, *a, **k: shown.append((title, text))),
    )
    return shown


class FailingBackend(VirtualPortBackend):
    name = "com0com"
    requires_elevation = True

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return [VirtualPort(com_name="COM5", backend_name=self.name, device_ids=("CNCA1",))]

    def create(self, com_number: int | None = None) -> VirtualPort:
        raise DriverError("创建虚拟串口对失败", exit_code=5, output=RAW)

    def delete(self, port: VirtualPort) -> None:
        raise DriverError("删除虚拟串口对失败", exit_code=5, output=RAW)

    def is_secure_boot_safe(self) -> bool:
        return False


def test_create_failure_shows_the_raw_driver_output(app, dialogs):
    tab = ClientTab(Config(), backend=FailingBackend())

    tab._on_create()

    assert dialogs, "失败必须弹窗"
    title, body = dialogs[-1]
    assert "创建" in title
    assert RAW in body
    tab.deleteLater()


def test_delete_failure_shows_the_raw_driver_output(app, dialogs):
    tab = ClientTab(Config(), backend=FailingBackend())
    tab.port_list.setCurrentRow(0)

    tab._on_delete()

    title, body = dialogs[-1]
    assert "删除" in title
    assert RAW in body
    tab.deleteLater()


def test_secure_boot_banner_is_hidden_for_a_safe_backend(app):
    class SafeBackend(FailingBackend):
        def is_secure_boot_safe(self) -> bool:
            return True

    tab = ClientTab(Config(), backend=SafeBackend())

    assert not tab.warning_banner.isVisibleTo(tab)
    tab.deleteLater()


def test_secure_boot_banner_is_shown_for_com0com(app):
    tab = ClientTab(Config(), backend=FailingBackend())

    assert tab.warning_banner.isVisibleTo(tab)
    assert "FLIGHTSIGNING" in tab.warning_banner.text()
    tab.deleteLater()


def test_failed_list_renders_an_empty_list_instead_of_raising(app):
    class BrokenList(FailingBackend):
        def list_ports(self) -> list[VirtualPort]:
            raise DriverError("setupc list 失败", exit_code=2, output="拒绝访问。")

    tab = ClientTab(Config(), backend=BrokenList())

    assert tab.port_list.count() == 0
    assert tab.delete_button.isEnabled() is False
    tab.deleteLater()
