"""客户端服务的契约：虚拟串口当 A 侧、远程 TCP 当 B 侧。

串口用内存端口替身（不占本机 COM 口），TCP 用 127.0.0.1 的临时端口——
真实但本地且快。最关键的一条是重连期间 A 侧保持打开：第三方程序不能
看到端口消失。
"""

from __future__ import annotations

import socket
import threading

import pytest

from remote_serial_tool.core.client_service import ClientService
from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.serial_ports import SerialPortBusyError, SerialSettings
from remote_serial_tool.core.tunnel import TunnelState
from tests.fakes import ManualScheduler, VirtualClock, wait_for

from tests.core.test_serial_transport import FakeSerial


class RemoteEnd:
    """扮演实验室电脑的 TCP 服务端：只听 127.0.0.1 的临时端口。"""

    def __init__(self) -> None:
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(8)
        self._server.settimeout(5.0)
        self.port = self._server.getsockname()[1]
        self._accepted: list[socket.socket] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._server.accept()
            except OSError:
                return
            sock.settimeout(5.0)
            with self._lock:
                self._accepted.append(sock)

    def connection(self, index: int = 0) -> socket.socket:
        assert wait_for(
            lambda: self._count() > index, timeout=5.0
        ), f"远程端没有收到第 {index + 1} 条连接"
        with self._lock:
            return self._accepted[index]

    def _count(self) -> int:
        with self._lock:
            return len(self._accepted)

    def drop(self, index: int = 0) -> None:
        """远程端主动断开某条连接——模拟服务端停止。"""
        try:
            self.connection(index).close()
        except OSError:
            pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            for sock in self._accepted:
                try:
                    sock.close()
                except OSError:
                    pass
            self._accepted.clear()


class Harness:
    """把客户端服务、它的假串口、远程端和回调收集绑在一起。"""

    def __init__(self, *, open_error: Exception | None = None) -> None:
        self.serials: list[FakeSerial] = []
        self.open_error = open_error
        self.remote = RemoteEnd()
        self.clock = VirtualClock()
        self.scheduler = ManualScheduler(self.clock)
        self.states: list[tuple[TunnelState, TunnelState]] = []
        self.traffic: list[tuple[Direction, float, bytes]] = []
        self.service = ClientService(
            SerialSettings("COM_TEST", 115200, 8, "None", "1"),
            "127.0.0.1",
            self.remote.port,
            serial_factory=self._factory,
            scheduler=self.scheduler,
            clock=self.clock.now,
            on_state=lambda old, new: self.states.append((old, new)),
            on_traffic=lambda d, ts, data: self.traffic.append((d, ts, data)),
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
        return self

    def wait_running(self, timeout: float = 5.0) -> "Harness":
        assert wait_for(
            lambda: self.service.state is TunnelState.RUNNING, timeout=timeout
        ), f"隧道没有进入 Running，当前是 {self.service.state}"
        return self

    def reconnect(self) -> None:
        """推进虚拟时钟，触发一次重连。"""
        self.scheduler.advance_and_run(3.0)

    def close(self) -> None:
        self.service.stop()
        self.remote.close()


@pytest.fixture
def harness():
    h = Harness()
    yield h
    h.close()


# ---- 启动 ----

def test_start_opens_the_virtual_serial_end_with_the_requested_settings(harness: Harness):
    harness.start()

    assert harness.serial.settings["port"] == "COM_TEST"
    assert harness.serial.settings["baudrate"] == 115200
    assert harness.serial.settings["parity"] == "N"
    assert harness.serial.settings["stopbits"] == 1


def test_start_connects_to_the_remote_end_and_reaches_running(harness: Harness):
    harness.start()

    harness.wait_running()
    harness.remote.connection()
    assert harness.service.is_running


def test_the_remote_address_is_reported_for_the_status_line(harness: Harness):
    harness.start()
    harness.wait_running()

    assert harness.service.remote_label == f"127.0.0.1:{harness.remote.port}"


# ---- 双向流量 ----

def test_bytes_from_the_virtual_serial_end_reach_the_remote(harness: Harness):
    harness.start()
    harness.wait_running()
    peer = harness.remote.connection()

    harness.serial.feed(b"\xaa\x55\x01\x02")

    assert peer.recv(16) == b"\xaa\x55\x01\x02"


def test_bytes_from_the_remote_reach_the_virtual_serial_end(harness: Harness):
    harness.start()
    harness.wait_running()
    peer = harness.remote.connection()

    peer.sendall(b"\x0f\x3c")

    assert wait_for(lambda: harness.serial.written == [b"\x0f\x3c"])


def test_both_directions_are_observed_with_timestamps(harness: Harness):
    harness.start()
    harness.wait_running()
    peer = harness.remote.connection()
    harness.clock.advance(1000.0)

    harness.serial.feed(b"from-third-party")
    peer.sendall(b"from-board")
    assert wait_for(lambda: harness.serial.written == [b"from-board"])
    assert wait_for(lambda: len(harness.traffic) >= 2)

    directions = {d for d, _, _ in harness.traffic}
    assert directions == {Direction.SERIAL_TO_TCP, Direction.TCP_TO_SERIAL}
    assert all(ts >= 1000.0 for _, ts, _ in harness.traffic), (
        "流量时间戳没有走注入的时钟"
    )


def test_stats_count_both_directions(harness: Harness):
    harness.start()
    harness.wait_running()
    peer = harness.remote.connection()

    harness.serial.feed(b"12345")
    peer.sendall(b"678")
    assert wait_for(lambda: harness.serial.written == [b"678"])
    assert wait_for(lambda: harness.service.stats().a_to_b_bytes == 5)

    stats = harness.service.stats()
    assert stats.a_to_b_bytes == 5
    assert stats.b_to_a_bytes == 3


# ---- 关键断言：重连期间虚拟串口保持打开 ----

def test_a_lost_connection_moves_to_retrying(harness: Harness):
    harness.start()
    harness.wait_running()

    harness.remote.drop()

    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)


def test_retrying_keeps_the_virtual_serial_port_open(harness: Harness):
    """本票最关键的行为：第三方程序不能看到端口消失。"""
    harness.start()
    harness.wait_running()

    harness.remote.drop()
    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)

    assert harness.serial.is_open, "重连期间虚拟串口被关闭了"
    assert harness.serial.closed == 0, "重连期间虚拟串口被关闭了"


def test_the_virtual_serial_port_stays_open_across_repeated_failures(harness: Harness):
    harness.start()
    harness.wait_running()

    for attempt in range(3):
        harness.remote.drop(attempt)
        assert wait_for(
            lambda: harness.service.state is TunnelState.RETRYING
        ), f"第 {attempt + 1} 次断线后没有进入 Retrying"
        assert harness.serial.closed == 0, (
            f"第 {attempt + 1} 次重连期间虚拟串口被关闭了"
        )
        harness.reconnect()
        assert wait_for(
            lambda: harness.service.state is TunnelState.RUNNING
        ), f"第 {attempt + 1} 次重连没有成功"


def test_a_retry_reconnects_and_data_flows_again(harness: Harness):
    harness.start()
    harness.wait_running()
    harness.remote.drop()
    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)

    harness.reconnect()
    harness.wait_running()

    peer = harness.remote.connection(1)
    harness.serial.feed(b"after-reconnect")
    assert peer.recv(32) == b"after-reconnect"


def test_a_server_side_stop_moves_to_retrying_without_crashing(harness: Harness):
    """服务端主动停止 = 远程端关连接。客户端必须进 Retrying，不是崩掉。"""
    harness.start()
    harness.wait_running()

    harness.remote.drop()

    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)
    assert harness.service.is_running


# ---- 停止 ----

def test_stop_releases_the_virtual_serial_port(harness: Harness):
    harness.start()
    harness.wait_running()

    harness.service.stop()

    assert harness.serial.closed >= 1
    assert harness.service.state is TunnelState.IDLE
    assert not harness.service.is_running


def test_stop_closes_the_remote_connection(harness: Harness):
    harness.start()
    harness.wait_running()
    peer = harness.remote.connection()

    harness.service.stop()

    assert peer.recv(16) == b""


def test_stop_cancels_a_pending_retry(harness: Harness):
    harness.start()
    harness.wait_running()
    harness.remote.drop()
    assert wait_for(lambda: harness.service.state is TunnelState.RETRYING)
    assert harness.scheduler.pending_count() >= 1

    harness.service.stop()

    assert harness.service.state is TunnelState.IDLE
    assert harness.scheduler.pending_count() == 0, "停止后还留着重连定时器"


def test_stop_is_idempotent(harness: Harness):
    harness.start()
    harness.wait_running()

    harness.service.stop()
    harness.service.stop()

    assert not harness.service.is_running


def test_stop_before_start_releases_nothing_and_does_not_raise():
    service = ClientService(SerialSettings("COM_TEST"), "127.0.0.1", 1)

    service.stop()

    assert not service.is_running
    assert service.state is TunnelState.IDLE


def test_stop_leaves_no_threads_behind(harness: Harness):
    before = {t.name for t in threading.enumerate()}
    harness.start()
    harness.wait_running()

    harness.service.stop()

    leaked = [
        t
        for t in threading.enumerate()
        if t.is_alive() and t.name not in before and "tunnel" in t.name.lower()
    ]
    assert leaked == [], f"stop() 之后残留线程：{leaked}"


# ---- 错误路径 ----

def test_a_busy_virtual_serial_port_raises_and_never_connects():
    busy = OSError(
        "could not open port 'COM8': PermissionError(13, '拒绝访问。', None, 5)"
    )
    h = Harness(open_error=busy)
    try:
        with pytest.raises(SerialPortBusyError):
            h.service.start()

        assert not h.service.is_running
        assert h.service.state is TunnelState.IDLE
    finally:
        h.close()


def test_a_busy_virtual_serial_port_does_not_connect_out():
    """串口打不开时不该先连出去——否则远程端会看到一个空转的连接。"""
    busy = OSError(
        "could not open port 'COM8': PermissionError(13, '拒绝访问。', None, 5)"
    )
    h = Harness(open_error=busy)
    try:
        with pytest.raises(SerialPortBusyError):
            h.service.start()

        assert h.remote._count() == 0
    finally:
        h.close()


def test_an_unreachable_remote_enters_retrying_and_keeps_the_serial_open():
    """连不上不是崩溃：进 Retrying，串口保持打开，等网络恢复。"""
    h = Harness()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    h.service.remote_port = probe.getsockname()[1]
    probe.close()
    try:
        h.service.start()

        assert wait_for(lambda: h.service.state is TunnelState.RETRYING, timeout=10.0)
        assert h.serial.closed == 0, "连不上时虚拟串口被关闭了"
        assert h.scheduler.pending_count() == 1, "连不上之后没有安排重试"
    finally:
        h.close()


# ---- 不依赖 Qt ----

@pytest.mark.parametrize(
    "module",
    [
        "remote_serial_tool.core.tcp_client",
        "remote_serial_tool.core.client_service",
    ],
)
def test_core_modules_do_not_pull_in_qt(module: str):
    import subprocess
    import sys

    code = (
        f"import sys; import {module};"
        "bad=[m for m in sys.modules if m.startswith('PySide6')];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"{module} 间接依赖了 Qt：{result.stdout}{result.stderr}"
