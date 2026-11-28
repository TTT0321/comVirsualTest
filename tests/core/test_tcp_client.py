"""客户端 TCP 侧：连出去、收发字节、断线可重连。

全部用 127.0.0.1 的临时端口真实连接——不碰外网、不碰硬件，但走的是真实
的 socket 语义（对端关闭读成 b""、写失败抛错），这正是隧道要依赖的部分。
"""

from __future__ import annotations

import socket
import threading
import time

import pytest

from remote_serial_tool.core.tcp_client import TcpClient, TcpConnectError
from remote_serial_tool.core.transport import Transport
from tests.fakes import wait_for


class LoopbackServer:
    """一个只听 127.0.0.1 的临时端口服务端，用来扮演实验室电脑。

    accept() 交给后台线程，测试用 connection() 等接入的那条连接。
    """

    def __init__(self) -> None:
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(4)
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
        """等第 index 条接入的连接，返回服务端这一侧的 socket。"""
        assert wait_for(lambda: self._count() > index, timeout=5.0), (
            f"服务端没有收到第 {index + 1} 条连接"
        )
        with self._lock:
            return self._accepted[index]

    def _count(self) -> int:
        with self._lock:
            return len(self._accepted)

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


def _closed_port() -> int:
    """拿一个刚关闭的端口号——连它必然被拒绝。

    注意本机的拒绝要花约 2 秒才回来（Windows 会先重传 SYN 再给 RST），
    因此下面的用例一律用缺省的 5 秒超时，别把它压到 2 秒——那会和拒绝
    本身赛跑，测试随机失败。
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_a_refused_connection_raises_instead_of_returning_a_dead_transport():
    """隧道靠这个异常进 Retrying；静默返回坏传输会让界面停在「运行中」。"""
    client = TcpClient("127.0.0.1", _closed_port())

    with pytest.raises(TcpConnectError) as info:
        client()

    assert "拒绝连接" in str(info.value)


def test_a_refused_connection_names_the_remote_address():
    port = _closed_port()
    client = TcpClient("127.0.0.1", port)

    with pytest.raises(TcpConnectError) as info:
        client()

    assert f"127.0.0.1:{port}" in str(info.value)


def test_the_client_is_usable_as_the_open_b_factory_after_a_failure():
    """一次连不上之后，同一个客户端必须还能再连——重连就是这么走的。"""
    port = _closed_port()
    client = TcpClient("127.0.0.1", port)
    with pytest.raises(TcpConnectError):
        client()

    server = LoopbackServer()
    client.port = server.port
    transport = None
    try:
        transport = client()
        assert isinstance(transport, Transport)
        server.connection()
    finally:
        if transport is not None:
            transport.close()
        server.close()


def test_a_remote_close_reads_as_eof():
    server = LoopbackServer()
    client = TcpClient("127.0.0.1", server.port)
    transport = None
    try:
        transport = client()
        peer = server.connection()
        peer.close()

        assert wait_for(lambda: transport.read() == b"")
    finally:
        if transport is not None:
            transport.close()
        server.close()


def test_close_releases_every_connection_it_opened():
    server = LoopbackServer()
    client = TcpClient("127.0.0.1", server.port)
    try:
        transport = client()
        peer = server.connection()

        client.close()

        assert wait_for(lambda: transport.is_closed)
        assert peer.recv(16) == b""
    finally:
        server.close()


def test_close_interrupts_an_in_flight_connect_attempt():
    """「断开」不能等连接超时：拔网线时 connect 会卡满超时。

    本机连一个关闭的端口要约 2 秒才被拒绝，因此「远快于 2 秒就返回」
    足以证明是 close() 打断的，而不是恰好等到拒绝。
    """
    client = TcpClient("127.0.0.1", _closed_port())
    outcome: list[object] = []
    started = threading.Event()

    def attempt() -> None:
        started.set()
        try:
            outcome.append(client())
        except BaseException as exc:  # noqa: BLE001 - 任何失败都算成功打断
            outcome.append(exc)

    thread = threading.Thread(target=attempt, daemon=True)
    thread.start()
    assert started.wait(timeout=2.0)
    time.sleep(0.1)  # 让 connect() 真正进入系统调用

    began = time.monotonic()
    client.close()
    thread.join(timeout=3.0)
    elapsed = time.monotonic() - began

    assert not thread.is_alive(), "close() 没有打断进行中的连接尝试"
    assert elapsed < 1.5, f"close() 花了 {elapsed:.2f} 秒才打断连接"
    assert outcome and isinstance(outcome[0], TcpConnectError)
    assert "取消" in str(outcome[0])


def test_connect_reaches_the_remote_end_and_carries_bytes_both_ways():
    server = LoopbackServer()
    client = TcpClient("127.0.0.1", server.port)
    transport = None
    try:
        transport = client()
        peer = server.connection()

        transport.write(b"\xaa\x55\x01")
        assert peer.recv(16) == b"\xaa\x55\x01"

        peer.sendall(b"\x0f\x3c")
        assert wait_for(lambda: transport.read() == b"\x0f\x3c")
    finally:
        if transport is not None:
            transport.close()
        server.close()
