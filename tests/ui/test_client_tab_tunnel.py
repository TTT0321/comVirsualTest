"""客户端 Tab 的连接装配：端口选择、启停、状态行、流量视图。

UI 整体按 spec 走手工验收，这里只钉住几处容易退化的装配行为：

- 连接时用的串口与远程地址确实来自界面；
- worker 线程的回调必须经过 Qt 信号才落到 widget 上；
- 断开要把服务收干净，包括状态定时器。

真正的隧道行为在 `tests/core/test_client_service.py` 里测，这里只用假服务。
"""

from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.serial_ports import SerialPortBusyError
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import VirtualPort, VirtualPortBackend
from remote_serial_tool.ui.client_tab import ClientTab


class SimpleBackend(VirtualPortBackend):
    name = "hhd"
    requires_elevation = True

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return [
            VirtualPort(com_name="COM10", peer="COM11", backend_name=self.name),
        ]

    def create(self, com_number: int | None = None) -> VirtualPort:
        raise AssertionError("这个用例不该创建端口")

    def delete(self, port: VirtualPort) -> None:
        raise AssertionError("这个用例不该删除端口")

    def is_secure_boot_safe(self) -> bool:
        return True


class FakeService:
    """记录启动参数、把回调交回测试的假客户端服务。"""

    def __init__(self, settings, host, port, **callbacks) -> None:
        self.settings = settings
        self.host = host
        self.port = port
        self.callbacks = callbacks
        self.started = 0
        self.stopped = 0
        self.start_error: BaseException | None = None
        self._state = TunnelState.IDLE

    def start(self) -> None:
        self.started += 1
        if self.start_error is not None:
            raise self.start_error
        self._state = TunnelState.CONNECTING
        self.callbacks["on_state"](TunnelState.IDLE, TunnelState.CONNECTING)

    def stop(self) -> None:
        self.stopped += 1
        self._state = TunnelState.IDLE

    @property
    def state(self) -> TunnelState:
        return self._state

    def stats(self) -> TunnelStats:
        return TunnelStats()

    @property
    def remote_label(self) -> str:
        return f"{self.host}:{self.port}"


class Harness:
    def __init__(self) -> None:
        self.services: list[FakeService] = []
        self.tab = ClientTab(
            Config(),
            backend=SimpleBackend(),
            service_factory=self._factory,
        )

    def _factory(self, settings, host, port, **callbacks) -> FakeService:
        service = FakeService(settings, host, port, **callbacks)
        self.services.append(service)
        return service

    @property
    def service(self) -> FakeService:
        assert self.services, "还没有创建过服务"
        return self.services[-1]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def harness(app):
    h = Harness()
    yield h
    h.tab.shutdown()
    h.tab.deleteLater()


def pump(app: QApplication, predicate, timeout: float = 2.0) -> bool:
    """跑事件循环直到条件成立——跨线程信号要靠它才落到槽上。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    app.processEvents()
    return predicate()


# ---- 端口下拉框 ----

def test_the_occupancy_combo_lists_the_available_virtual_ports(harness: Harness):
    combo = harness.tab.occupy_combo

    assert [combo.itemData(i) for i in range(combo.count())] == ["COM10", "COM11"]


def test_the_occupancy_combo_is_empty_without_any_virtual_port(app):
    class NoPorts(SimpleBackend):
        def list_ports(self) -> list[VirtualPort]:
            return []

    tab = ClientTab(Config(), backend=NoPorts(), service_factory=lambda *a, **k: None)
    try:
        assert tab.occupy_combo.count() == 0
        assert not tab.connect_button.isEnabled()
    finally:
        tab.deleteLater()


# ---- 连接 ----

def test_connecting_uses_the_selected_port_and_the_remote_address(harness: Harness):
    tab = harness.tab
    tab.occupy_combo.setCurrentIndex(tab.occupy_combo.findData("COM11"))
    tab.host_edit.setText("10.0.0.7")
    tab.remote_port_edit.setText("9100")

    assert tab.connect_remote() is True

    service = harness.service
    assert service.settings.device == "COM11"
    assert service.settings.baudrate == 115200
    assert service.host == "10.0.0.7"
    assert service.port == 9100


def test_a_connected_tunnel_disables_connect_and_enables_disconnect(harness: Harness):
    tab = harness.tab

    tab.connect_remote()

    assert not tab.connect_button.isEnabled()
    assert tab.disconnect_button.isEnabled()


def test_the_status_line_shows_connecting_right_after_connect(harness: Harness):
    harness.tab.connect_remote()

    assert "连接中" in harness.tab.tunnel_status_label.text()


def test_an_empty_remote_address_is_refused_without_starting(harness: Harness):
    harness.tab.host_edit.setText("")

    assert harness.tab.connect_remote() is False
    assert harness.services == []
    assert "远程 IP" in harness.tab.tunnel_status_label.text()


def test_an_out_of_range_remote_port_is_refused_without_starting(harness: Harness):
    harness.tab.remote_port_edit.setText("70000")

    assert harness.tab.connect_remote() is False
    assert harness.services == []
    assert "端口" in harness.tab.tunnel_status_label.text()


def test_a_busy_virtual_port_is_reported_and_does_not_leave_a_service(harness: Harness):
    harness.tab._service_factory = lambda *a, **k: _raising_service(
        SerialPortBusyError("串口 COM10 被其他程序占用（端口冲突）。")
    )

    assert harness.tab.connect_remote() is False
    assert harness.tab.service is None
    assert "占用" in harness.tab.tunnel_status_label.text()


def _raising_service(error: BaseException) -> FakeService:
    service = FakeService(None, "", 0, on_state=lambda *a: None)
    service.start_error = error
    return service


# ---- 状态与流量来自 worker 线程 ----

def test_a_state_change_from_a_worker_thread_reaches_the_status_line(harness: Harness):
    tab = harness.tab
    tab.connect_remote()
    on_state = harness.service.callbacks["on_state"]

    worker = threading.Thread(
        target=lambda: on_state(TunnelState.CONNECTING, TunnelState.RUNNING)
    )
    worker.start()
    worker.join(timeout=2.0)

    assert pump(app_of(tab), lambda: "运行中" in tab.tunnel_status_label.text())
    assert "运行中" in tab.tunnel_status_label.text()


def test_traffic_from_a_worker_thread_reaches_the_log_view(harness: Harness):
    tab = harness.tab
    tab.connect_remote()
    on_traffic = harness.service.callbacks["on_traffic"]

    worker = threading.Thread(
        target=lambda: on_traffic(Direction.SERIAL_TO_TCP, 1.0, b"\xaa\x55")
    )
    worker.start()
    worker.join(timeout=2.0)

    assert pump(app_of(tab), lambda: tab.log_view.buffer.pending_lines > 0)
    tab.log_view.flush()

    text = tab.log_view.toPlainText()
    assert "AA 55" in text
    assert Direction.SERIAL_TO_TCP.label in text


def app_of(widget) -> QApplication:
    return QApplication.instance()


# ---- 断开 ----

def test_disconnect_stops_the_service_and_releases_the_buttons(harness: Harness):
    tab = harness.tab
    tab.connect_remote()

    tab.disconnect_remote()

    assert harness.service.stopped == 1
    assert tab.connect_button.isEnabled()
    assert not tab.disconnect_button.isEnabled()
    assert "空闲" in tab.tunnel_status_label.text()


def test_disconnect_is_a_no_op_when_not_connected(harness: Harness):
    harness.tab.disconnect_remote()

    assert harness.services == []


def test_shutdown_stops_the_service_and_the_status_timer(harness: Harness):
    tab = harness.tab
    tab.connect_remote()

    tab.shutdown()

    assert harness.service.stopped == 1
    assert not tab._status_timer.isActive()
