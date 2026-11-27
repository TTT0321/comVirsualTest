"""服务端的 TCP 监听与接入循环。

服务端的 B 侧不是「连出去」，而是「等客户端连进来」。隧道的 open_b 工厂
签名是 () -> Transport，因此这里的接缝是一个可重复调用的工厂：每次调用
阻塞等待下一个客户端，把它包成 TcpTransport 返回。

端口被占用必须**在开始监听时**就报出来，而不是等隧道反复重试 3 秒一次
——否则用户看到的是「状态在重试」而不是「端口冲突」。所以监听在 start()
里同步建立，失败立刻抛 TcpListenError。

接入循环本身跑在后台线程里，退出靠 Event + 关闭监听 socket 唤醒 accept()。
"""

from __future__ import annotations

import logging
import socket
import sys
import threading

from remote_serial_tool.core.transport import Transport

logger = logging.getLogger(__name__)

# 监听队列长度：当前只服务一个客户端，但留点余量让第二个连接不会立刻被拒。
LISTEN_BACKLOG = 1
# accept() 的轮询间隔，用于让停止信号能被及时看到（Windows 上关闭监听
# socket 不一定能唤醒 accept()）。
ACCEPT_POLL_SECONDS = 0.2
# 单次 recv() 的字节数上限。
RECV_CHUNK = 4096


class TcpListenError(Exception):
    """无法在指定端口上监听。消息面向用户。"""


class TcpTransport(Transport):
    """一条已建立的 TCP 连接。"""

    def __init__(self, sock: socket.socket, peer: tuple | None = None) -> None:
        self._socket = sock
        self.peer = peer or _peer_of(sock)
        self._closed = threading.Event()

    @property
    def peer_host(self) -> str:
        return str(self.peer[0]) if self.peer else ""

    @property
    def peer_label(self) -> str:
        """状态栏里显示的客户端标识，例如 `192.168.1.5:52133`。"""
        if not self.peer:
            return ""
        return f"{self.peer[0]}:{self.peer[1]}"

    @property
    def is_closed(self) -> bool:
        return self._closed.is_set()

    def read(self) -> bytes:
        while not self._closed.is_set():
            try:
                data = self._socket.recv(RECV_CHUNK)
            except OSError as exc:
                # shutdown/close 会让阻塞中的 recv 抛错，等同于对端关闭
                logger.debug("TCP 读取结束：%s", exc)
                return b""
            if not data:
                return b""  # 对端关闭
            return bytes(data)
        return b""

    def write(self, data: bytes) -> None:
        if self._closed.is_set():
            return
        try:
            self._socket.sendall(data)
        except OSError as exc:
            # 让隧道看到写入失败并进入 Retrying，而不是在这里吞掉
            raise ConnectionError(f"向客户端 {self.peer_label} 写入失败：{exc}") from exc

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            logger.debug("shutdown 失败", exc_info=True)
        try:
            self._socket.close()
        except OSError:
            logger.debug("关闭 socket 失败", exc_info=True)


class TcpListener:
    """监听一个 TCP 端口，把每个接入的客户端交给隧道当 B 侧。

    用法：start() 同步建立监听（端口冲突在此抛出），然后把它当 open_b
    工厂传给 Tunnel。stop() 关闭监听与当前连接。
    """

    def __init__(self, port: int, host: str = "0.0.0.0") -> None:
        self.port = int(port)
        self.host = host
        self._server: socket.socket | None = None
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._accepted: list[TcpTransport] = []
        self._pending: list[TcpTransport] = []
        self._waiting = threading.Condition(self._lock)

    # ---- 生命周期 ----

    def start(self) -> None:
        """同步建立监听。端口被占用时抛 TcpListenError。"""
        with self._lock:
            if self._server is not None:
                return
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                _configure_reuse(server)
                server.bind((self.host, self.port))
                server.listen(LISTEN_BACKLOG)
                server.settimeout(ACCEPT_POLL_SECONDS)
            except OSError as exc:
                _close_socket_quietly(server)
                raise TcpListenError(_listen_error_message(self.port, exc)) from exc
            self._server = server
            self._stopping.clear()

    def stop(self) -> None:
        """关闭监听与已接入的连接。可重复调用。"""
        with self._lock:
            server = self._server
            self._server = None
            accepted = list(self._accepted)
            pending = list(self._pending)
            self._accepted.clear()
            self._pending.clear()
            self._stopping.set()
            self._waiting.notify_all()

        _close_socket_quietly(server)
        for transport in [*accepted, *pending]:
            transport.close()

    # ---- open_b 工厂 ----

    def accept_one(self) -> Transport:
        """阻塞等待下一个客户端，返回它的 Transport。

        隧道会在 B 侧断开后再次调用，因此这个方法可以被反复调用：客户端
        断开后监听仍在，服务端继续等下一个。
        """
        while True:
            with self._lock:
                if self._stopping.is_set():
                    raise ConnectionError("监听已停止")
                if self._pending:
                    transport = self._pending.pop(0)
                    self._accepted.append(transport)
                    return transport
                server = self._server
            if server is None:
                raise ConnectionError("监听未启动")

            try:
                sock, peer = server.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                if self._stopping.is_set():
                    raise ConnectionError("监听已停止") from exc
                logger.debug("accept 失败：%s", exc)
                continue

            transport = TcpTransport(sock, peer)
            with self._lock:
                if self._stopping.is_set():
                    transport.close()
                    raise ConnectionError("监听已停止")
                self._accepted.append(transport)
            return transport

    def __call__(self) -> Transport:
        """作为 Tunnel 的 open_b 工厂使用。"""
        return self.accept_one()

    # ---- 观察 ----

    @property
    def is_listening(self) -> bool:
        with self._lock:
            return self._server is not None

    @property
    def bound_port(self) -> int:
        """实际监听的端口。传 0 时由系统分配，测试用它拿临时端口。"""
        with self._lock:
            server = self._server
        if server is None:
            return self.port
        try:
            return int(server.getsockname()[1])
        except OSError:
            return self.port

    def accepted_peers(self) -> list[str]:
        with self._lock:
            return [t.peer_label for t in self._accepted]


def _peer_of(sock: socket.socket) -> tuple | None:
    try:
        return sock.getpeername()
    except OSError:
        return None


def _configure_reuse(server: socket.socket) -> None:
    """Windows 上不设 SO_REUSEADDR。

    Windows 的 SO_REUSEADDR 语义是「允许抢占别人的端口」，会让端口冲突
    静默地变成两个进程各监听一半连接；而 SO_EXCLUSIVEADDRUSE 又与
    「stop() 后立刻重新绑定」冲突。不设这个选项时，Windows 默认就允许
    立即重绑刚关闭的监听端口，同时正确拒绝已被占用的端口。
    """
    if not _IS_WINDOWS:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


_IS_WINDOWS = sys.platform == "win32"


def _close_socket_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        logger.debug("关闭监听 socket 失败", exc_info=True)


def _listen_error_message(port: int, exc: OSError) -> str:
    """把 bind 失败翻译成人话：端口冲突 vs 权限 vs 其他。"""
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    if code in (10048, 48) or "address already in use" in str(exc).lower():
        return (
            f"TCP 端口 {port} 已被占用，无法监听。请换一个端口后重试。"
        )
    if code in (10013, 13) or "permission" in str(exc).lower():
        return f"没有权限监听 TCP 端口 {port}。请换一个 1024 以上的端口。"
    return f"无法监听 TCP 端口 {port}：{exc}"
