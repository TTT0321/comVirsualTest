"""服务端：把物理串口当 A 侧、把接入的 TCP 客户端当 B 侧，接成一条隧道。

服务端自己不中继字节——中继全部由 Tunnel 完成。这里只做三件事：

1. 按 SerialSettings 打开物理串口（打开失败翻译成面向用户的错误）；
2. 同步建立 TCP 监听，端口冲突立刻报错，而不是让隧道反复重试；
3. 把 Tunnel 的状态、流量、客户端地址转给界面。

启动顺序有意为之：先开串口，再开监听。串口被占用时**不启动 TCP**——否则
用户会看到一个在监听但永远没数据流动的服务，比直接报错更难排查。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from remote_serial_tool.core.observer import Direction, TrafficCallback
from remote_serial_tool.core.serial_ports import (
    SerialPortError,
    SerialSettings,
    classify_open_error,
)
from remote_serial_tool.core.serial_transport import SerialTransport
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tcp_listener import TcpListenError, TcpListener
from remote_serial_tool.core.transport import Transport
from remote_serial_tool.core.tunnel import Tunnel, TunnelState

logger = logging.getLogger(__name__)

# 状态回调：(旧状态, 新状态)
StateCallback = Callable[[TunnelState, TunnelState], None]
# 客户端变更回调：接入时为地址，断开时为空串
PeerCallback = Callable[[str], None]


class ServerService:
    """服务端角色的一次「运行中」会话。

    一个实例对应一次启动→停止。停止后可以再建一个新实例，也可以重复
    start()/stop()：串口与 socket 都在 stop() 里被释放。

    serial_factory 与 listener_factory 是注入接缝，让整条链路能在没有
    真实串口的前提下被测出来（监听用 127.0.0.1 的临时端口）。
    """

    def __init__(
        self,
        settings: SerialSettings,
        listen_port: int,
        *,
        listen_host: str = "0.0.0.0",
        serial_factory=None,
        listener_factory: Callable[[int, str], TcpListener] | None = None,
        on_state: StateCallback | None = None,
        on_traffic: TrafficCallback | None = None,
        on_peer: PeerCallback | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.listen_port = int(listen_port)
        self._listen_host = listen_host
        self._serial_factory = serial_factory
        self._make_listener = listener_factory or (
            lambda port, host: TcpListener(port, host=host)
        )
        self._on_state = on_state
        self._on_traffic = on_traffic
        self._on_peer = on_peer
        self._on_error = on_error

        self._lock = threading.RLock()
        self._serial: SerialTransport | None = None
        self._listener: TcpListener | None = None
        self._tunnel: Tunnel | None = None
        self._peer = ""

    # ---- 生命周期 ----

    def start(self) -> None:
        """打开串口并开始监听。串口被占用时抛 SerialPortBusyError。

        任何一步失败都会把已经建立的资源收回去，不留半个运行中的服务。
        """
        with self._lock:
            if self._tunnel is not None:
                return
            self._serial = self._open_serial()
            try:
                self._listener = self._make_listener(self.listen_port, self._listen_host)
                self._listener.start()
            except TcpListenError:
                self._release_serial()
                raise

            listener = self._listener
            self._tunnel = Tunnel(
                self._serial,
                self._open_peer_transport,
                on_state=self._handle_state,
                on_traffic=self._on_traffic,
            )
            self._tunnel.start()

    def stop(self) -> None:
        """停止隧道、关闭串口与监听。可重复调用。

        顺序要紧：先关监听，让阻塞在 accept() 里的连接线程立刻醒来，再停
        隧道。反过来的话隧道要等 join 超时，停止会卡住两秒。
        """
        with self._lock:
            tunnel = self._tunnel
            self._tunnel = None
            listener = self._listener
            self._listener = None
            serial = self._serial
            self._serial = None
            had_peer = bool(self._peer)
            self._peer = ""

        if listener is not None:
            listener.stop()
        if tunnel is not None:
            tunnel.stop()
        if serial is not None:
            serial.close()
        if had_peer:
            self._notify_peer("")

    # ---- 观察 ----

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._tunnel is not None

    @property
    def state(self) -> TunnelState:
        with self._lock:
            tunnel = self._tunnel
        return tunnel.state if tunnel is not None else TunnelState.IDLE

    @property
    def peer(self) -> str:
        with self._lock:
            return self._peer

    @property
    def bound_port(self) -> int:
        with self._lock:
            listener = self._listener
        return listener.bound_port if listener is not None else self.listen_port

    def stats(self) -> TunnelStats:
        with self._lock:
            tunnel = self._tunnel
        return tunnel.stats() if tunnel is not None else TunnelStats()

    # ---- 内部 ----

    def _open_serial(self) -> SerialTransport:
        """按参数打开串口，失败时抛出面向用户的 SerialPortError。"""
        options = {
            "port": self.settings.device,
            "baudrate": self.settings.baudrate,
            "bytesize": self.settings.bytesize,
            "parity": self.settings.parity_constant,
            "stopbits": self.settings.stopbits_constant,
        }
        try:
            return SerialTransport(serial_factory=self._serial_factory, **options)
        except Exception as exc:
            logger.debug("打开串口失败：%s", exc)
            raise classify_open_error(self.settings.device, exc) from exc

    def _open_peer_transport(self) -> Transport:
        """隧道的 B 侧：等一个客户端连进来。"""
        with self._lock:
            listener = self._listener
        if listener is None:
            raise ConnectionError("监听未启动")
        transport = listener.accept_one()
        peer = getattr(transport, "peer_label", "")
        with self._lock:
            self._peer = peer
        self._notify_peer(peer)
        return transport

    def _handle_state(self, old: TunnelState, new: TunnelState) -> None:
        # 隧道进入 Retrying 说明客户端断了；监听仍在，串口保持打开
        if new in (TunnelState.RETRYING, TunnelState.IDLE):
            with self._lock:
                had_peer = bool(self._peer)
                self._peer = ""
            if had_peer:
                self._notify_peer("")
        if self._on_state is not None:
            self._on_state(old, new)

    def _notify_peer(self, peer: str) -> None:
        if self._on_peer is not None:
            self._on_peer(peer)

    def _release_serial(self) -> None:
        with self._lock:
            serial = self._serial
            self._serial = None
        if serial is not None:
            serial.close()

    def report_error(self, message: str) -> None:
        """把错误转给界面。服务端不弹窗——弹窗是界面层的事。"""
        if self._on_error is not None:
            self._on_error(message)
        else:
            logger.warning("%s", message)
