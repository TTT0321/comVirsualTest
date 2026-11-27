"""客户端 Tab 的注入装配：面板接到当前服务、两个目标真的分流、计数正确。

真正的注入行为（写哪一侧）在 `tests/core/test_injection_routing.py` 里用
假传输与真实本地 socket 测；这里只钉住界面这一层的装配：

- 没连接时发不出去，连接后才可用；
- 面板把界面上的模式/目标/内容交给服务，且目标不会被吞成一个；
- 断开时定时任务必须停掉，不留后台还在发；
- RX 计数来自流量信号，跨线程也必须落到界面上；
- 定时重复在真实 QTimer 下能跑起来并停得掉。
"""

from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.core.injection import InjectionError, InjectionTarget
from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import VirtualPort, VirtualPortBackend
from remote_serial_tool.ui.client_tab import ClientTab
from remote_serial_tool.ui.inject_panel import ManualRepeatTimer, QtRepeatTimer


class SimpleBackend(VirtualPortBackend):
    name = "hhd"
    requires_elevation = True

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return [VirtualPort(com_name="COM10", peer="COM11", backend_name=self.name)]

    def create(self, com_number: int | None = None) -> VirtualPort:
        raise AssertionError("这个用例不该创建端口")

    def delete(self, port: VirtualPort) -> None:
        raise AssertionError("这个用例不该删除端口")

    def is_secure_boot_safe(self) -> bool:
        return True


class RecordingService:
    """假客户端服务：记录注入调用，可预设失败。"""

    def __init__(self, settings, host, port, **callbacks) -> None:
        self.settings = settings
        self.host = host
        self.port = port
        self.callbacks = callbacks
        self.injections: list[tuple[object, bytes]] = []
        self.started = 0
        self.stopped = 0
        self.inject_error: BaseException | None = None
        self._state = TunnelState.IDLE

    def start(self) -> None:
        self.started += 1
        self._state = TunnelState.CONNECTING

    def stop(self) -> None:
        self.stopped += 1
        self._state = TunnelState.IDLE

    def inject(self, target, data: bytes) -> int:
        if self.inject_error is not None:
            raise self.inject_error
        self.injections.append((target, data))
        return len(data)

    @property
    def state(self) -> TunnelState:
        return self._state

    def stats(self) -> TunnelStats:
        return TunnelStats()

    @property
    def remote_label(self) -> str:
        return f"{self.host}:{self.port}"


class Harness:
    def __init__(self, timer_factory=None) -> None:
        self.services: list[RecordingService] = []
        self.timer = ManualRepeatTimer()
        self.tab = ClientTab(
            Config(),
            backend=SimpleBackend(),
            service_factory=self._factory,
            inject_timer_factory=timer_factory or (lambda: self.timer),
        )

    def _factory(self, settings, host, port, **callbacks) -> RecordingService:
        service = RecordingService(settings, host, port, **callbacks)
        self.services.append(service)
        return service

    @property
    def service(self) -> RecordingService:
        assert self.services, "还没有创建过服务"
        return self.services[-1]

    @property
    def panel(self):
        return self.tab.inject_panel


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
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    app.processEvents()
    return predicate()


def connect(harness: Harness) -> None:
    assert harness.tab.connect_remote() is True


# ---- 可用性 ----

def test_injection_is_unavailable_until_connected(harness: Harness):
    assert not harness.panel.send_button.isEnabled()
    assert not harness.panel.repeat_check.isEnabled()


def test_connecting_enables_injection(harness: Harness):
    connect(harness)

    assert harness.panel.send_button.isEnabled()
    assert harness.panel.repeat_check.isEnabled()


def test_disconnecting_disables_injection_again(harness: Harness):
    connect(harness)

    harness.tab.disconnect_remote()

    assert not harness.panel.send_button.isEnabled()


def test_disconnecting_stops_a_running_repeat(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.repeat_check.setChecked(True)
    assert harness.panel.sender.is_repeating

    harness.tab.disconnect_remote()

    assert not harness.panel.sender.is_repeating
    assert not harness.panel.repeat_check.isChecked()
    assert not harness.timer.is_active


# ---- 两个目标真的分流 ----

def test_sending_with_the_tunnel_target_reaches_the_service_as_tunnel(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("*IDN?")
    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.TUNNEL.value)
    )

    assert harness.panel.send_once() is True

    assert harness.service.injections == [(InjectionTarget.TUNNEL, b"*IDN?")]


def test_sending_with_the_serial_target_reaches_the_service_as_serial(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.SERIAL.value)
    )

    assert harness.panel.send_once() is True

    assert harness.service.injections == [(InjectionTarget.SERIAL, b"AT")]


def test_the_target_choice_is_not_collapsed_into_one_send(harness: Harness):
    """本票的核心：两个目标必须是两个不同的落点，不能都变成「发送」。"""
    connect(harness)
    harness.panel.payload_edit.setPlainText("X")

    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.TUNNEL.value)
    )
    harness.panel.send_once()
    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.SERIAL.value)
    )
    harness.panel.send_once()

    assert harness.service.injections == [
        (InjectionTarget.TUNNEL, b"X"),
        (InjectionTarget.SERIAL, b"X"),
    ]


def test_the_panel_offers_both_targets_with_their_labels(harness: Harness):
    combo = harness.panel.target_combo

    values = [combo.itemData(i) for i in range(combo.count())]
    labels = [combo.itemText(i) for i in range(combo.count())]

    assert values == ["tunnel", "serial"]
    assert labels == ["隧道", "虚拟串口"]


# ---- 模式 ----

def test_hex_mode_parses_the_input_before_sending(harness: Harness):
    connect(harness)
    harness.panel.hex_radio.setChecked(True)
    harness.panel.payload_edit.setPlainText("01 02\nFF")

    assert harness.panel.send_once() is True

    assert harness.service.injections == [(InjectionTarget.TUNNEL, b"\x01\x02\xff")]


def test_multiline_hex_pasted_across_lines_is_accepted(harness: Harness):
    """HEX 串常常按行分组贴进来：换行是分隔符，不是错误。"""
    connect(harness)
    harness.panel.hex_radio.setChecked(True)
    harness.panel.payload_edit.setPlainText("01 02 03\r\n04 05\r\n\r\n06")

    assert harness.panel.send_once() is True

    assert harness.service.injections == [
        (InjectionTarget.TUNNEL, b"\x01\x02\x03\x04\x05\x06")
    ]


def test_ascii_append_newline_is_honoured(harness: Harness):
    connect(harness)
    harness.panel.newline_check.setChecked(True)
    harness.panel.payload_edit.setPlainText("AT")

    harness.panel.send_once()

    assert harness.service.injections == [(InjectionTarget.TUNNEL, b"AT\r\n")]


def test_bad_hex_never_reaches_the_service_and_is_explained(harness: Harness):
    connect(harness)
    harness.panel.hex_radio.setChecked(True)
    harness.panel.payload_edit.setPlainText("012")

    assert harness.panel.send_once() is False

    assert harness.service.injections == []
    assert "奇数" in harness.panel.status_label.text()


def test_the_newline_option_is_disabled_in_hex_mode(harness: Harness):
    harness.panel.hex_radio.setChecked(True)
    assert not harness.panel.newline_check.isEnabled()

    harness.panel.ascii_radio.setChecked(True)
    assert harness.panel.newline_check.isEnabled()


# ---- 定时重复（手动定时器） ----

def test_repeat_sends_repeatedly_until_cancelled(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.repeat_check.setChecked(True)

    harness.timer.tick()
    harness.timer.tick()
    count = len(harness.service.injections)

    harness.panel.repeat_check.setChecked(False)
    harness.timer.tick()

    assert count >= 3
    assert len(harness.service.injections) == count
    assert not harness.timer.is_active


def test_the_interval_comes_from_the_spin_box(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.interval_spin.setValue(250)

    harness.panel.repeat_check.setChecked(True)

    assert harness.timer.intervals[-1] == 250


def test_a_bad_payload_does_not_leave_the_repeat_box_checked(harness: Harness):
    connect(harness)
    harness.panel.hex_radio.setChecked(True)
    harness.panel.payload_edit.setPlainText("012")

    harness.panel.repeat_check.setChecked(True)

    assert not harness.panel.repeat_check.isChecked()
    assert not harness.panel.sender.is_repeating


def test_a_service_error_stops_the_repeat_and_unchecks_the_box(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.service.inject_error = InjectionError("TCP 侧当前没有连接（正在重连）")

    harness.panel.repeat_check.setChecked(True)

    assert not harness.panel.sender.is_repeating
    assert not harness.panel.repeat_check.isChecked()


# ---- 计数 ----

def test_tx_counter_grows_with_successful_sends(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")

    harness.panel.send_once()
    harness.panel.send_once()

    assert "隧道 发:4" in harness.panel.counters_text()


def test_tx_counter_is_kept_per_target(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("ABC")

    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.TUNNEL.value)
    )
    harness.panel.send_once()
    harness.panel.target_combo.setCurrentIndex(
        harness.panel.target_combo.findData(InjectionTarget.SERIAL.value)
    )
    harness.panel.send_once()

    text = harness.panel.counters_text()
    assert "隧道 发:3" in text
    assert "虚拟串口 发:3" in text


def test_rx_counter_follows_the_observed_traffic_direction(harness: Harness):
    connect(harness)

    harness.service.callbacks["on_traffic"](Direction.TCP_TO_SERIAL, 1.0, b"\x01\x02")
    harness.service.callbacks["on_traffic"](Direction.SERIAL_TO_TCP, 1.0, b"\x03")

    text = harness.panel.counters_text()
    assert "隧道 发:0 收:2" in text
    assert "虚拟串口 发:0 收:1" in text


def test_rx_counter_reaches_the_panel_from_a_worker_thread(harness: Harness):
    connect(harness)
    on_traffic = harness.service.callbacks["on_traffic"]

    worker = threading.Thread(
        target=lambda: on_traffic(Direction.TCP_TO_SERIAL, 1.0, b"\xaa\x55\x01")
    )
    worker.start()
    worker.join(timeout=2.0)

    assert pump(app_of(harness), lambda: "收:3" in harness.panel.counters_text())
    assert "隧道 发:0 收:3" in harness.panel.counters_text()


def test_the_counters_are_visible_in_a_label(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.send_once()

    assert "发:2" in harness.panel.counters_label.text()


def test_the_counters_label_names_both_targets_from_the_start(harness: Harness):
    text = harness.panel.counters_label.text()

    assert "隧道" in text
    assert "虚拟串口" in text


def app_of(widget) -> QApplication:
    return QApplication.instance()


# ---- 真实 QTimer 下的定时重复 ----

def test_a_real_q_timer_repeats_and_cancels(app):
    """不注入手动定时器，走真实的 QTimer：验证它确实在事件循环里重复。"""
    h = Harness(timer_factory=QtRepeatTimer)
    try:
        connect(h)
        h.panel.payload_edit.setPlainText("AT")
        h.panel.interval_spin.setValue(20)

        h.panel.repeat_check.setChecked(True)
        assert pump(app, lambda: len(h.service.injections) >= 3, timeout=3.0)
        sent_before_cancel = len(h.service.injections)

        h.panel.repeat_check.setChecked(False)
        # 取消后不能再有新的发送
        time.sleep(0.15)
        app.processEvents()

        assert len(h.service.injections) == sent_before_cancel
        assert not h.panel.sender.is_repeating
    finally:
        h.tab.shutdown()
        h.tab.deleteLater()


def test_shutdown_stops_a_running_repeat(harness: Harness):
    connect(harness)
    harness.panel.payload_edit.setPlainText("AT")
    harness.panel.repeat_check.setChecked(True)

    harness.tab.shutdown()

    assert not harness.panel.sender.is_repeating
    assert not harness.timer.is_active
