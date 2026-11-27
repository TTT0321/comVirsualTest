"""TCP 监听与接入循环：用 127.0.0.1 的临时端口真实验证，不碰外网。"""

from __future__ import annotations

import socket
import threading

import pytest

from remote_serial_tool.core.tcp_listener import TcpListenError, TcpListener, TcpTransport
from remote_serial_tool.core.transport import Transport
from tests.fakes import wait_for


def _connect(port: int) -> socket.socket:
    client = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    client.settimeout(2.0)
    return client


@pytest.fixture
def listener():
    lst = TcpListener(0, host="127.0.0.1")
    lst.start()
    yield lst
    lst.stop()


# ---- 监听 ----


def test_listening_reports_the_bound_port(listener: TcpListener):
    assert listener.bound_port > 0
    assert listener.is_listening


def test_a_port_already_in_use_is_reported_as_a_conflict(listener: TcpListener):
    busy = TcpListener(listener.bound_port, host="127.0.0.1")

    with pytest.raises(TcpListenError) as info:
        busy.start()

    assert "占用" in str(info.value)
    assert str(listener.bound_port) in str(info.value)


def test_stop_releases_the_port_so_it_can_be_bound_again(listener: TcpListener):
    port = listener.bound_port
    listener.stop()

    again = TcpListener(port, host="127.0.0.1")
    try:
        again.start()
        assert again.is_listening
    finally:
        again.stop()


def test_stop_is_idempotent(listener: TcpListener):
    listener.stop()
    listener.stop()

    assert not listener.is_listening


# ---- 接入 ----


def test_accept_returns_a_transport_for_the_connecting_client(listener: TcpListener):
    client = _connect(listener.bound_port)
    try:
        transport = listener.accept_one()
    finally:
        client.close()

    assert isinstance(transport, Transport)
    assert transport.peer_host == "127.0.0.1"
    transport.close()


def test_the_client_address_is_reported_for_the_status_line(listener: TcpListener):
    client = _connect(listener.bound_port)
    try:
        transport = listener.accept_one()

        assert transport.peer_label.startswith("127.0.0.1:")
        assert listener.accepted_peers() == [transport.peer_label]
    finally:
        client.close()
        transport.close()


def test_bytes_from_the_client_come_out_of_read(listener: TcpListener):
    client = _connect(listener.bound_port)
    try:
        transport = listener.accept_one()

        client.sendall(b"\xaa\x55\x01")
        assert wait_for(lambda: transport.read() == b"\xaa\x55\x01")
    finally:
        client.close()
        transport.close()


def test_bytes_written_are_received_by_the_client(listener: TcpListener):
    client = _connect(listener.bound_port)
    try:
        transport = listener.accept_one()

        transport.write(b"\x0f\x3c")
        assert client.recv(16) == b"\x0f\x3c"
    finally:
        client.close()
        transport.close()


def test_a_client_disconnect_reads_as_eof(listener: TcpListener):
    client = _connect(listener.bound_port)
    transport = listener.accept_one()
    try:
        client.close()

        assert wait_for(lambda: transport.read() == b"")
    finally:
        transport.close()


def test_after_a_client_disconnects_the_listener_keeps_accepting(listener: TcpListener):
    """客户端断开后继续监听——这是验收标准之一。"""
    first = _connect(listener.bound_port)
    transport_a = listener.accept_one()
    first.close()
    assert wait_for(lambda: transport_a.read() == b"")
    transport_a.close()

    second = _connect(listener.bound_port)
    try:
        transport_b = listener.accept_one()
        assert transport_b.peer_host == "127.0.0.1"
        transport_b.close()
    finally:
        second.close()


def test_stop_wakes_a_blocked_accept(listener: TcpListener):
    result: list[object] = []

    def wait_for_client() -> None:
        try:
            result.append(listener.accept_one())
        except Exception as exc:  # 停止时允许抛错，但不能卡住
            result.append(exc)

    thread = threading.Thread(target=wait_for_client, daemon=True)
    thread.start()

    listener.stop()
    thread.join(timeout=3.0)

    assert not thread.is_alive(), "stop() 之后 accept_one() 还卡着"
    assert result and isinstance(result[0], Exception)


def test_closing_a_transport_is_idempotent(listener: TcpListener):
    client = _connect(listener.bound_port)
    transport = listener.accept_one()
    client.close()

    transport.close()
    transport.close()

    assert transport.is_closed


def test_transport_close_shuts_the_connection_down(listener: TcpListener):
    client = _connect(listener.bound_port)
    transport = listener.accept_one()

    transport.close()

    try:
        assert client.recv(16) == b""
    finally:
        client.close()


def test_the_listener_is_usable_as_the_open_b_factory(listener: TcpListener):
    """Tunnel 的 open_b 签名是 () -> Transport，监听器要能直接当它用。"""
    client = _connect(listener.bound_port)
    try:
        transport = listener()

        assert isinstance(transport, Transport)
        assert transport.peer_host == "127.0.0.1"
    finally:
        client.close()
        transport.close()
