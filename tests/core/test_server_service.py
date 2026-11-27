"""服务端服务的契约：串口与监听的生命周期、端口冲突、双向流量。

串口用内存端口替身（不占本机 COM 口），TCP 用 127.0.0.1 的临时端口——
真实但本地且快。
"""

from __future__ import annotations

import socket
import threading

import pytest

from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.serial_ports import (
    SerialPortBusyError,
    SerialPortMissingError,
    SerialSettings,
)
from remote_serial_tool.core.server_service import ServerService
from remote_serial_tool.core.tcp_listener import TcpListenError
from remote_serial_tool.core.tunnel import TunnelState
from tests.fakes import wait_for

from tests.core.test_serial_transport import FakeSerial


class Harness:
    """把服务端、它的假串口和回调收集绑在一起。"""

    def __init__(self, *, open_error: Exception | None = None) -> None:
        self.serials: list[FakeSerial] = []
        self.open_error = open_error
        self.states: list[tuple[TunnelState, TunnelState]] = []
        self.traffic: list[tuple[Direction, float, bytes]] = []
        self.peers: list[str] = []
        self.service = ServerService(
            SerialSettings("COM_TEST", 115200, 8, "None", "1"),
            0,
            listen_host="127.0.0.1",
            serial_factory=self._factory,
            on_state=lambda old, new: self.states.append((old, new)),
            on_traffic=lambda d, ts, data: self.traffic.append((d, ts, data)),
            on_peer=self.peers.append,
        )

    def _factory(self, **kwargs):
        if self.open_error is not None:
            raise self.open_error
        fake = FakeSerial(kwargs.get("port", "COM_TEST"))
        fake.settings = kwargs
        self.serials.append(fake)
        return fake

    @property
    def serial(self) -> FakeSerial:
        assert self.serials, "串口从未被打开"
        return self.serials[-1]

    def start(self) -> "Harness":
        self.service.start()
        assert wait_for(lambda: self.service.state is TunnelState.CONNECTING), (
            f"启动后状态是 {self.service.state}"
        )
        return self

    def connect(self) -> socket.socket:
        return socket.create_connection(("127.0.0.1", self.service.bound_port), timeout=2.0)


@pytest.fixture
def harness():
    h = Harness()
    yield h
    h.service.stop()


# ---- 启动 ----


def test_start_opens_the_serial_port_with_the_requested_settings(harness: Harness):
    harness.start()

    assert harness.serial.settings["port"] == "COM_TEST"
    assert harness.serial.settings["baudrate"] == 115200
    assert harness.serial.settings["bytesize"] == 8
    assert harness.serial.settings["parity"] == "N"
    assert harness.serial.settings["stopbits"] == 1


def test_start_listens_on_the_requested_port(harness: Harness):
    harness.start()

    assert harness.service.bound_port > 0
    assert harness.service.is_running


def test_before_a_client_arrives_the_state_is_connecting(harness: Harness):
    """服务端在等客户端，此时还不是 Running。"""
    harness.start()

    assert harness.service.state is TunnelState.CONNECTING


def test_a_connected_client_is_reported_by_address(harness: Harness):
    harness.start()
    client = harness.connect()
    try:
        assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)
        assert wait_for(lambda: bool(harness.service.peer))
        assert harness.service.peer.startswith("127.0.0.1:")
        assert harness.peers[-1] == harness.service.peer
    finally:
        client.close()


# ---- 双向流量 ----


def test_serial_bytes_reach_the_tcp_client(harness: Harness):
    harness.start()
    client = harness.connect()
    try:
        assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

        harness.serial.feed(b"\xaa\x55\x01\x02")

        assert client.recv(16) == b"\xaa\x55\x01\x02"
    finally:
        client.close()


def test_tcp_bytes_reach_the_serial_port(harness: Harness):
    harness.start()
    client = harness.connect()
    try:
        assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

        client.sendall(b"\x0f\x3c")

        assert wait_for(lambda: harness.serial.written == [b"\x0f\x3c"])
    finally:
        client.close()


def test_both_directions_are_observed_with_timestamps(harness: Harness):
    harness.start()
    client = harness.connect()
    try:
        assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

        harness.serial.feed(b"from-board")
        client.sendall(b"from-client")
        assert wait_for(lambda: harness.serial.written == [b"from-client"])
        assert wait_for(lambda: len(harness.traffic) >= 2)

        directions = {d for d, _, _ in harness.traffic}
        assert directions == {Direction.SERIAL_TO_TCP, Direction.TCP_TO_SERIAL}
        assert all(ts > 0 for _, ts, _ in harness.traffic)
    finally:
        client.close()


def test_stats_count_both_directions(harness: Harness):
    harness.start()
    client = harness.connect()
    try:
        assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)
        harness.serial.feed(b"12345")
        client.sendall(b"678")
        assert wait_for(lambda: harness.serial.written == [b"678"])
        assert wait_for(lambda: harness.service.stats().a_to_b_bytes == 5)

        stats = harness.service.stats()
        assert stats.a_to_b_bytes == 5
        assert stats.b_to_a_bytes == 3
    finally:
        client.close()


# ---- 客户端断开后继续监听，串口保持打开 ----


def test_a_client_disconnect_keeps_the_serial_port_open(harness: Harness):
    harness.start()
    client = harness.connect()
    assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

    client.close()

    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)
    assert harness.serial.is_open, "客户端断开后串口被关闭了"
    assert harness.serial.closed == 0, "客户端断开后串口被关闭了"


def test_a_client_disconnect_clears_the_reported_peer(harness: Harness):
    harness.start()
    client = harness.connect()
    assert wait_for(lambda: bool(harness.service.peer))

    client.close()

    assert wait_for(lambda: harness.service.peer == "")
    assert harness.peers[-1] == ""


def test_the_next_client_can_connect_after_a_disconnect(harness: Harness):
    harness.start()
    first = harness.connect()
    assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)
    first.close()
    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)

    second = harness.connect()
    try:
        assert wait_for(
            lambda: harness.service.state is TunnelState.RUNNING, timeout=5.0
        ), "客户端断开后没有继续监听"
        harness.serial.feed(b"after-reconnect")
        assert second.recv(32) == b"after-reconnect"
    finally:
        second.close()


# ---- 停止 ----


def test_stop_releases_the_serial_port(harness: Harness):
    harness.start()

    harness.service.stop()

    assert harness.serial.closed >= 1
    assert harness.service.state is TunnelState.IDLE
    assert not harness.service.is_running


def test_stop_releases_the_listen_port(harness: Harness):
    harness.start()
    port = harness.service.bound_port

    harness.service.stop()

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()


def test_stop_closes_the_connected_client(harness: Harness):
    harness.start()
    client = harness.connect()
    assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

    harness.service.stop()

    try:
        assert client.recv(16) == b""
    finally:
        client.close()


def test_stop_is_idempotent(harness: Harness):
    harness.start()

    harness.service.stop()
    harness.service.stop()

    assert not harness.service.is_running


def test_the_service_can_be_started_again_after_stop(harness: Harness):
    harness.start()
    port = harness.service.bound_port
    harness.service.stop()

    again = ServerService(
        SerialSettings("COM_TEST"),
        port,
        listen_host="127.0.0.1",
        serial_factory=harness._factory,
    )
    try:
        again.start()
        assert again.is_running
    finally:
        again.stop()


def test_stop_leaves_no_threads_behind(harness: Harness):
    before = {t.name for t in threading.enumerate()}
    harness.start()
    client = harness.connect()
    assert wait_for(lambda: harness.service.state is TunnelState.RUNNING)

    harness.service.stop()
    client.close()

    leaked = [
        t
        for t in threading.enumerate()
        if t.is_alive() and t.name not in before and "tunnel" in t.name.lower()
    ]
    assert leaked == [], f"stop() 之后残留线程：{leaked}"


# ---- 错误路径 ----


def test_a_busy_serial_port_raises_a_port_conflict_and_does_not_listen():
    busy = OSError(
        "could not open port 'COM8': PermissionError(13, '拒绝访问。', None, 5)"
    )
    h = Harness(open_error=busy)

    with pytest.raises(SerialPortBusyError):
        h.service.start()

    assert not h.service.is_running
    assert h.service.state is TunnelState.IDLE


def test_a_busy_serial_port_leaves_the_tcp_port_free():
    busy = OSError(
        "could not open port 'COM8': PermissionError(13, '拒绝访问。', None, 5)"
    )
    h = Harness(open_error=busy)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    h.service.listen_port = port

    with pytest.raises(SerialPortBusyError):
        h.service.start()

    # 串口失败时不该占用监听端口
    check = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        check.bind(("127.0.0.1", port))
    finally:
        check.close()


def test_a_missing_serial_port_is_reported_differently_from_a_busy_one():
    missing = OSError(
        "could not open port 'COM42': FileNotFoundError(2, '系统找不到指定的文件。', None, 2)"
    )
    h = Harness(open_error=missing)

    with pytest.raises(SerialPortMissingError):
        h.service.start()


def test_a_busy_tcp_port_is_reported_as_a_conflict_and_releases_the_serial():
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    h = Harness()
    h.service.listen_port = port
    try:
        with pytest.raises(TcpListenError) as info:
            h.service.start()
        assert "占用" in str(info.value)
        assert h.serial.closed >= 1, "监听失败后串口没被释放"
        assert not h.service.is_running
    finally:
        holder.close()


# ---- 不依赖 Qt ----


@pytest.mark.parametrize(
    "module",
    [
        "remote_serial_tool.core.serial_ports",
        "remote_serial_tool.core.serial_transport",
        "remote_serial_tool.core.tcp_listener",
        "remote_serial_tool.core.server_service",
    ],
)
def test_core_modules_do_not_pull_in_qt(module: str):
    """服务端的核心逻辑必须能脱离界面独立测试。"""
    import subprocess
    import sys

    code = (
        f"import sys; import {module};"
        "bad=[m for m in sys.modules if m.startswith('PySide6')];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"{module} 间接依赖了 Qt：{result.stdout}{result.stderr}"
