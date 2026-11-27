"""客户端 TCP 侧：连出去，并把连接交给隧道当 B 侧。

服务端的 B 侧是「等别人连进来」（`tcp_listener.py`），客户端的 B 侧是
「连出去」。两者对隧道来说形状相同：一个可反复调用的 `() -> Transport`
工厂。区别在失败语义——连接失败必须**抛异常**，隧道才会进 Retrying 并
在 3 秒后重试；如果这里静默返回一个坏传输，用户看到的是「运行中」却
永远没有数据。

连接超时必须有界：连一个不可达的 IP 时，操作系统默认要等 20 秒以上，
期间 `断开` 按下去像是没反应。超时值可注入，测试因此不必真的等。
"""

from __future__ import annotations

import logging
import socket
import threading

from remote_serial_tool.core.tcp_listener import TcpTransport
from remote_serial_tool.core.transport import Transport

logger = logging.getLogger(__name__)

# 连接超时：既要容忍慢网络，又不能让「断开」看起来卡死。
CONNECT_TIMEOUT_SECONDS = 5.0


class TcpConnectError(ConnectionError):
    """连不上远程端。消息面向用户，不携带 traceback。"""


class TcpClient:
    """一条可反复重建的 TCP 客户端连接。

    作为 Tunnel 的 open_b 工厂使用：每次调用都新建一条连接，因此重连
    不需要额外的状态。close() 收掉所有由它建立的连接，让「断开」彻底。
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: float = CONNECT_TIMEOUT_SECONDS,
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self._timeout = float(timeout)
        self._lock = threading.Lock()
        self._pending: set[socket.socket] = set()
        self._transports: list[TcpTransport] = []
        self._closing = False

    @property
    def label(self) -> str:
        """状态栏里显示的远程地址，例如 `192.168.1.100:8888`。"""
        return f"{self.host}:{self.port}"

    def __call__(self) -> Transport:
        """建立一条连接。失败抛 TcpConnectError。"""
        sock = self._connect()
        transport = TcpTransport(sock, (self.host, self.port))
        with self._lock:
            self._transports.append(transport)
        return transport

    def close(self) -> None:
        """关掉所有连接，并打断进行中的连接尝试。可重复调用。"""
        with self._lock:
            self._closing = True
            pending = list(self._pending)
            self._pending.clear()
            transports = list(self._transports)
            self._transports.clear()

        for sock in pending:
            _close_socket_quietly(sock)
        for transport in transports:
            transport.close()

    # ---- 内部 ----

    def _connect(self) -> socket.socket:
        """解析地址并逐个尝试，直到有一条连上。"""
        try:
            addresses = socket.getaddrinfo(
                self.host, self.port, type=socket.SOCK_STREAM
            )
        except OSError as exc:
            raise TcpConnectError(
                f"无法解析远程地址 {self.label}：{exc}"
            ) from exc

        last_error: OSError | None = None
        for family, socktype, proto, _, address in addresses:
            sock = socket.socket(family, socktype, proto)
            if not self._register(sock):
                _close_socket_quietly(sock)
                raise TcpConnectError("连接已取消")
            try:
                sock.settimeout(self._timeout)
                sock.connect(address)
            except OSError as exc:
                last_error = exc
                self._forget(sock)
                _close_socket_quietly(sock)
                # close() 会关掉进行中的 socket，connect 于是抛
                # WSAENOTSOCK 之类的噪音。用户点的是「断开」，不该看到它。
                if self._closing:
                    raise TcpConnectError("连接已取消") from exc
                continue

            self._forget(sock)
            if self._closing:
                _close_socket_quietly(sock)
                raise TcpConnectError("连接已取消")
            # 必须回到阻塞模式：带着超时读会被 TcpTransport 当成对端关闭，
            # 于是空闲连接每隔几秒就「掉线」一次。
            sock.settimeout(None)
            return sock

        raise TcpConnectError(
            _connect_error_message(self.label, last_error, self._timeout)
        )

    def _register(self, sock: socket.socket) -> bool:
        with self._lock:
            if self._closing:
                return False
            self._pending.add(sock)
            return True

    def _forget(self, sock: socket.socket) -> None:
        with self._lock:
            self._pending.discard(sock)


def _close_socket_quietly(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError:
        logger.debug("关闭 socket 失败", exc_info=True)


def _connect_error_message(
    label: str, exc: OSError | None, timeout: float
) -> str:
    """把 connect 失败翻译成人话：拒绝 / 超时 / 其他。"""
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    text = str(exc).lower() if exc is not None else ""
    if isinstance(exc, TimeoutError) or "timed out" in text:
        return f"连接 {label} 超时（{timeout:g} 秒）。请检查远程地址与网络。"
    if code in (10061, 61) or "refused" in text:
        return f"远程端 {label} 拒绝连接。请确认服务端已启动并正在监听。"
    if code in (10065, 113) or "unreachable" in text:
        return f"无法到达 {label}。请检查网络连接。"
    return f"无法连接 {label}：{exc}"
