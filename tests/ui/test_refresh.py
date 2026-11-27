"""刷新行为：运行中也能刷新，刷新不会静默换掉正在用的端口。

这两条都曾经是 bug：刷新按钮在运行中被禁用（点了没反应，用户以为
功能坏了），以及刷新后找不到原端口时下拉框静默跳到第一项（服务还在
用旧端口，界面却显示另一个）。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.core.serial_ports import SerialPortInfo
from remote_serial_tool.drivers.base import VirtualPort
from remote_serial_tool.ui.client_tab import ClientTab
from remote_serial_tool.ui.server_tab import ServerTab


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class PortProvider:
    def __init__(self, ports):
        self.ports = list(ports)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return list(self.ports)


class Backend:
    name = "com0com"
    requires_elevation = True

    def __init__(self, ports):
        self.ports = list(ports)
        self.calls = 0

    def probe(self):
        return True

    def list_ports(self):
        self.calls += 1
        return list(self.ports)

    def create(self, com_number=None):
        raise NotImplementedError

    def delete(self, port):
        raise NotImplementedError

    def is_secure_boot_safe(self):
        return False


class FakeService:
    """只提供 UI 读取的字段，用于伪造「运行中」。"""

    from remote_serial_tool.core.tunnel import TunnelState

    state = TunnelState.IDLE
    peer = ""
    bound_port = 0

    def __init__(self, device: str = "") -> None:
        self.settings = type("S", (), {"device": device})()
        self.stats = type(
            "T", (), {"serial_rx": 0, "serial_tx": 0, "tcp_rx": 0, "tcp_tx": 0}
        )()


def make_server(app, provider) -> ServerTab:
    tab = ServerTab(Config(), port_provider=provider)
    tab.show()
    app.processEvents()
    return tab


def make_client(app, backend) -> ClientTab:
    tab = ClientTab(Config(), backend=backend)
    tab.show()
    app.processEvents()
    return tab


# ---- 服务端 ----


def test_server_refresh_button_stays_enabled_while_running(app):
    """刷新是只读的，运行中也该能点——否则新插的串口永远刷不出来。"""
    provider = PortProvider([SerialPortInfo(device="COM1", description="旧")])
    tab = make_server(app, provider)
    tab._service = FakeService("COM1")
    tab._set_running_ui(True)

    assert tab.refresh_button.isEnabled()


def test_server_refresh_picks_up_a_newly_plugged_port(app):
    provider = PortProvider([SerialPortInfo(device="COM1", description="旧")])
    tab = make_server(app, provider)

    provider.ports.append(SerialPortInfo(device="COM9", description="新插的"))
    tab.refresh_ports()

    devices = [tab.port_combo.itemData(i) for i in range(tab.port_combo.count())]
    assert "COM9" in devices


def test_server_refresh_keeps_a_running_port_that_disappeared(app):
    """正在用的端口从枚举里消失时不能静默换掉，服务其实还在用它。"""
    provider = PortProvider([SerialPortInfo(device="COM1", description="旧")])
    tab = make_server(app, provider)
    tab._service = FakeService("COM1")
    tab._set_running_ui(True)

    provider.ports = [SerialPortInfo(device="COM9", description="别的")]
    tab.refresh_ports()

    assert tab.selected_port() == "COM1"
    devices = [tab.port_combo.itemData(i) for i in range(tab.port_combo.count())]
    assert "COM1" in devices
    assert "COM9" in devices


def test_server_refresh_still_follows_the_config_when_idle(app):
    """没在运行时没有「正在用」的概念，原端口没了就该让位。"""
    provider = PortProvider([SerialPortInfo(device="COM1", description="旧")])
    tab = make_server(app, provider)

    provider.ports = [SerialPortInfo(device="COM9", description="别的")]
    tab.refresh_ports()

    assert tab.selected_port() == "COM9"


# ---- 客户端 ----


def test_client_refresh_button_stays_enabled_while_running(app):
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)
    tab._service = FakeService("COM10")
    tab._set_running_ui(True)

    assert tab.refresh_button.isEnabled()


def test_client_probe_button_stays_enabled_while_running(app):
    """检测只读地探驱动，运行中也可能想看看驱动还在不在。"""
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)
    tab._service = FakeService("COM10")
    tab._set_running_ui(True)

    assert tab.probe_button.isEnabled()


def test_client_delete_stays_disabled_while_running(app):
    """删除会改系统状态，运行中必须禁掉。"""
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)
    tab._service = FakeService("COM10")
    tab._set_running_ui(True)

    assert not tab.delete_button.isEnabled()


def test_client_selecting_a_port_while_running_does_not_enable_delete(app):
    """刷新后列表非空、用户又点了某一行，删除按钮不能因此解禁。"""
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)
    tab._service = FakeService("COM10")
    tab._set_running_ui(True)

    tab.port_list.setCurrentRow(0)

    assert not tab.delete_button.isEnabled()


def test_client_refresh_picks_up_a_new_pair(app):
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)

    backend.ports.append(VirtualPort(com_name="COM30", peer="COM31", backend_name="com0com"))
    tab.refresh_ports()

    labels = [tab.port_list.item(i).text() for i in range(tab.port_list.count())]
    assert len(labels) == 2
    assert any("COM30" in label for label in labels)


def test_client_refresh_keeps_the_occupied_port_in_the_dropdown(app):
    """运行中刷新不能把正在占用的那一端从下拉框里刷掉。"""
    backend = Backend([VirtualPort(com_name="COM10", peer="COM11", backend_name="com0com")])
    tab = make_client(app, backend)
    tab._service = FakeService("COM10")
    tab._set_running_ui(True)

    backend.ports = [VirtualPort(com_name="COM30", peer="COM31", backend_name="com0com")]
    tab.refresh_ports()

    ports = [tab.occupy_combo.itemData(i) for i in range(tab.occupy_combo.count())]
    assert "COM10" in ports
    assert tab.selected_occupy_port() == "COM10"
