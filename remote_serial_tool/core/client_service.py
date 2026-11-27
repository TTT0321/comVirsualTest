"""客户端：把工具占用的虚拟串口一端当 A 侧、把远程 TCP 当 B 侧，接成一条隧道。

与服务端镜像对称（见 `server_service.py`）：

| | 服务端 | 客户端 |
|---|---|---|
| A 侧 | 物理串口 | 虚拟串口对中工具占用的那一端 |
| B 侧 | 等客户端连进来 | 连出去到远程 TCP |

中继仍然全部由 Tunnel 完成，这里只做三件事：

1. 按 SerialSettings 打开工具占用的那一端虚拟串口（打开失败翻译成面向
   用户的错误）；
2. 把 TcpClient 当 open_b 工厂交给隧道——连不上就抛异常，隧道进 Retrying；
3. 把 Tunnel 的状态、流量、远程地址转给界面。

启动顺序有意为之：先开虚拟串口，再连远程。串口打不开时**不连接**——
否则远程端会看到一个连上了却永远没数据的客户端，比直接报错更难排查。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from remote_serial_tool.core.injection import InjectionError, InjectionTarget
from remote_serial_tool.core.observer import TrafficCallback
from remote_serial_tool.core.serial_ports import (
    SerialSettings,
    classify_open_error,
)
from remote_serial_tool.core.serial_transport import SerialTransport
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tcp_client import TcpClient
from remote_serial_tool.core.tunnel import (
    Scheduler,
    Tunnel,
    TunnelState,
    TunnelWriteError,
)

logger = logging.getLogger(__name__)

# 状态回调：(旧状态, 新状态)
StateCallback = Callable[[TunnelState, TunnelState], None]


def _coerce_target(target: InjectionTarget | str) -> InjectionTarget:
    """接受枚举或它的 value。界面下拉框存的是字符串，不该逼它导入枚举。"""
    if isinstance(target, InjectionTarget):
        return target
    try:
        return InjectionTarget(target)
    except ValueError as exc:
        raise InjectionError(f"未知的注入目标：{target!r}") from exc


class ClientService:
    """客户端角色的一次「运行中」会话。

    一个实例对应一次连接→断开。断开后可以再建新实例，也可以重复
    start()/stop()：虚拟串口与 socket 都在 stop() 里被释放。

    serial_factory、scheduler、clock 是注入接缝，让整条链路能在没有真实
    串口、不真的等 3 秒的前提下被测出来（TCP 走 127.0.0.1 的临时端口）。
    """

    def __init__(
        self,
        settings: SerialSettings,
        remote_host: str,
        remote_port: int,
        *,
        serial_factory=None,
        scheduler: Scheduler | None = None,
        clock: Callable[[], float] | None = None,
        on_state: StateCallback | None = None,
        on_traffic: TrafficCallback | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.remote_host = str(remote_host)
        self.remote_port = int(remote_port)
        self._serial_factory = serial_factory
        self._scheduler = scheduler
        self._clock = clock
        self._on_state = on_state
        self._on_traffic = on_traffic
        self._on_error = on_error

        self._lock = threading.RLock()
        self._serial: SerialTransport | None = None
        self._client: TcpClient | None = None
        self._tunnel: Tunnel | None = None

    # ---- 生命周期 ----

    def start(self) -> None:
        """打开虚拟串口并开始连接远程端。

        串口被占用时抛 SerialPortBusyError，且不会连出去。连不上远程端
        不算启动失败——隧道自己会进 Retrying 并每 3 秒重试。
        """
        with self._lock:
            if self._tunnel is not None:
                return
            self._serial = self._open_serial()
            try:
                self._client = TcpClient(self.remote_host, self.remote_port)
                self._tunnel = Tunnel(
                    self._serial,
                    self._client,
                    scheduler=self._scheduler,
                    clock=self._clock,
                    on_state=self._on_state,
                    on_traffic=self._on_traffic,
                )
                self._tunnel.start()
            except Exception:
                self._release_all()
                raise

    def stop(self) -> None:
        """停止隧道并释放虚拟串口与 socket。可重复调用。

        顺序要紧：先关客户端（打断进行中的连接尝试，让 open_b 立刻返回），
        再停隧道，最后兜底关一次串口——隧道的 stop() 会关 A 侧，但串口
        打不开的失败路径上隧道根本不存在。
        """
        with self._lock:
            tunnel = self._tunnel
            self._tunnel = None
            client = self._client
            self._client = None
            serial = self._serial
            self._serial = None

        if client is not None:
            client.close()
        if tunnel is not None:
            tunnel.stop()
        if serial is not None:
            serial.close()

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
    def remote_label(self) -> str:
        """远程地址，例如 `192.168.1.100:8888`。"""
        return f"{self.remote_host}:{self.remote_port}"

    def stats(self) -> TunnelStats:
        with self._lock:
            tunnel = self._tunnel
        return tunnel.stats() if tunnel is not None else TunnelStats()

    # ---- 注入 ----

    def inject(self, target: InjectionTarget | str, data: bytes) -> int:
        """向指定的一侧写入字节，返回写入的字节数。

        这是注入功能的唯一接缝。两种目标走**不同的路**，绝不合并：

        - TUNNEL → 交给隧道写 B 侧（TCP）。第三方程序看不到这些字节。
        - SERIAL → 直接写工具占用的那一端虚拟串口（A 侧）。对端由第三方
          程序持有，因此它会读到这些字节，如同自己发出的一样。

        传显式目标而不是把两条传输暴露出去：调用方（界面）只需要知道
        「发给谁」，不必也不该知道传输对象长什么样。

        失败一律抛 InjectionError，消息面向用户。空字节是合法的空操作。
        """
        if not data:
            return 0
        resolved = _coerce_target(target)
        with self._lock:
            tunnel = self._tunnel
            serial = self._serial
        if tunnel is None:
            raise InjectionError("尚未连接，无法注入。请先连接远程端。")

        if resolved is InjectionTarget.TUNNEL:
            try:
                return tunnel.write_to_b(data)
            except TunnelWriteError as exc:
                raise InjectionError(str(exc)) from exc

        if serial is None:
            raise InjectionError("虚拟串口未打开，无法注入。")
        try:
            serial.write(data)
        except Exception as exc:
            logger.debug("注入到虚拟串口失败：%s", exc)
            raise InjectionError(f"写入虚拟串口失败：{exc}") from exc
        return len(data)

    # ---- 内部 ----

    def _open_serial(self) -> SerialTransport:
        """打开工具占用的那一端虚拟串口，失败时抛出面向用户的错误。"""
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
            logger.debug("打开虚拟串口失败：%s", exc)
            raise classify_open_error(self.settings.device, exc) from exc

    def _release_all(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
            serial = self._serial
            self._serial = None
        if client is not None:
            client.close()
        if serial is not None:
            serial.close()

    def report_error(self, message: str) -> None:
        """把错误转给界面。客户端不弹窗——弹窗是界面层的事。"""
        if self._on_error is not None:
            self._on_error(message)
        else:
            logger.warning("%s", message)
