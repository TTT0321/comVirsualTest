"""隧道：在两条传输之间双向中继字节，并把自身的状态暴露给旁观者。

关键约束：网络侧（B 侧）断开时，隧道进入 Retrying，而**虚拟串口侧
（A 侧）保持打开**。第三方程序看到的端口始终存在，只是暂时没有数据；
否则它会因端口消失而崩溃或退出。只有 B 侧会被重建。

为此，A 侧的中继是一条贯穿隧道整个生命周期的线程，B 侧的中继则随每条
B 侧传输新建、随它断开而结束。没有 B 侧可用时，A 侧中继不去读串口——
数据留在串口自己的缓冲里，等网络恢复后再流动，而不是被读出来丢掉。

本模块不依赖 Qt，只用标准库的 threading，因此可以脱离界面独立测试。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import Enum

from remote_serial_tool.core.observer import Direction, TrafficCallback
from remote_serial_tool.core.stats import StatsCounter, TunnelStats
from remote_serial_tool.core.transport import Transport

logger = logging.getLogger(__name__)

# 重连间隔：3 秒，无限次
RETRY_INTERVAL_SECONDS = 3.0


class TunnelState(Enum):
    """隧道的可观察状态。"""

    IDLE = "Idle"
    CONNECTING = "Connecting"
    RUNNING = "Running"
    RETRYING = "Retrying"

    def __str__(self) -> str:
        return self.value


# 状态变更回调：(旧状态, 新状态)
StateCallback = Callable[[TunnelState, TunnelState], None]

# 重连调度：call_later(delay, callback) 返回一个带 cancel() 的句柄
Scheduler = Callable[[float, Callable[[], None]], object]


class TunnelWriteError(Exception):
    """此刻无法向 B 侧写入。消息面向用户，直接显示在状态行上。

    三种情形：隧道没启动、没有 B 侧可用（连接中/重连中）、写出去失败。
    它们对用户的含义相同——这一次注入没有送到远程端。
    """


def _default_scheduler(delay: float, callback: Callable[[], None]) -> threading.Timer:
    """真实时钟下的调度器：一个守护定时器。测试里换成手动调度器。"""
    timer = threading.Timer(delay, callback)
    timer.daemon = True
    timer.start()
    return timer


class Tunnel:
    """把两条传输接成一条字节通路。

    A 侧是虚拟串口对中工具占用的那一端，B 侧是网络那一端。B 侧由 open_b
    工厂按需重建；A 侧只在隧道整体停止时才关闭。

    线程模型：一条 A→B 中继线程（与隧道同寿）、每条 B 侧传输一条 B→A
    中继线程、加上连接尝试本身。stop() 负责把它们全部收干净。
    """

    def __init__(
        self,
        a: Transport,
        open_b: Callable[[], Transport],
        *,
        clock: Callable[[], float] | None = None,
        scheduler: Scheduler | None = None,
        on_state: StateCallback | None = None,
        on_traffic: TrafficCallback | None = None,
        retry_interval: float = RETRY_INTERVAL_SECONDS,
    ) -> None:
        self._a = a
        self._open_b = open_b
        self._clock = clock or time.monotonic
        self._schedule = scheduler or _default_scheduler
        self._on_state = on_state
        self._on_traffic = on_traffic
        self._retry_interval = retry_interval

        self._state = TunnelState.IDLE
        self._lock = threading.RLock()
        self._stats = StatsCounter()

        # 停止信号：中继线程与重连回调都以它为准
        self._stopping = threading.Event()
        # 有 B 侧可用了就唤醒 A→B 中继
        self._b_ready = threading.Condition(self._lock)

        self._b: Transport | None = None
        self._epoch = 0  # 每成功连上一次 B 侧就 +1
        self._a_pump: threading.Thread | None = None
        self._b_pumps: list[threading.Thread] = []
        self._retry_handle: object | None = None

    # ---- 观察 ----

    @property
    def state(self) -> TunnelState:
        with self._lock:
            return self._state

    def stats(self) -> TunnelStats:
        return self._stats.snapshot()

    # ---- 注入 ----

    def write_to_b(self, data: bytes) -> int:
        """直接向 B 侧写入字节，返回写入的字节数。

        这是注入到「隧道」的落点：字节走 TCP 出去，不经过虚拟串口，因此
        第三方程序看不到它们。隧道自己不会把这段字节当作中继流量——注入
        不是旁观的对象，计数与 on_traffic 都不动。

        没有 B 侧可用时抛 TunnelWriteError 而不是静默丢弃：用户按下「发送」
        却什么也没发生，比看到一句「正在重连」难查得多。
        """
        if not data:
            return 0
        with self._lock:
            b = self._b
            stopping = self._stopping.is_set()
            state = self._state
        if stopping or state is TunnelState.IDLE:
            raise TunnelWriteError("隧道未启动，无法注入。请先连接远程端。")
        if b is None:
            raise TunnelWriteError(
                "TCP 侧当前没有连接（正在重连），无法注入到隧道。"
            )
        try:
            b.write(data)
        except Exception as exc:
            logger.debug("注入到 B 侧失败：%s", exc)
            raise TunnelWriteError(f"写入远程端失败：{exc}") from exc
        return len(data)

    def _set_state(self, new: TunnelState) -> None:
        with self._lock:
            old = self._state
            if old is new:
                return
            self._state = new
        logger.debug("隧道状态 %s → %s", old, new)
        if self._on_state is not None:
            self._on_state(old, new)

    # ---- 生命周期 ----

    def start(self) -> None:
        """开始连接。立即返回；连接与中继都在后台线程里。"""
        with self._lock:
            if self._state is not TunnelState.IDLE:
                return
            self._stopping.clear()

        self._set_state(TunnelState.CONNECTING)

        self._a_pump = threading.Thread(
            target=self._pump_a_to_b, name="tunnel-relay-a-to-b", daemon=True
        )
        self._a_pump.start()
        threading.Thread(
            target=self._connect_and_run, name="tunnel-connect", daemon=True
        ).start()

    def stop(self) -> None:
        """停止隧道并回到 Idle。可从任意状态调用，可重复调用。

        这是整体收摊：工具释放自己占用的那一端虚拟串口，因此 A 侧也会被
        关闭（仅当它曾被启动）。只有 Retrying 才保证 A 侧不动。
        """
        with self._lock:
            already_idle = self._state is TunnelState.IDLE
            self._stopping.set()
            b = self._b
            self._b = None
            handle = self._retry_handle
            self._retry_handle = None
            pumps = list(self._b_pumps)
            self._b_pumps.clear()
            a_pump = self._a_pump
            self._a_pump = None
            started = a_pump is not None
            self._b_ready.notify_all()

        _cancel(handle)

        # 关掉两侧以唤醒阻塞在 read() 里的中继线程；没启动过就别碰 A 侧
        _close_quietly(b)
        if started:
            _close_quietly(self._a)

        for thread in [*pumps, a_pump]:
            if thread is not None and thread.ident is not None:
                if thread is not threading.current_thread():
                    thread.join(timeout=2.0)

        if not already_idle:
            self._set_state(TunnelState.IDLE)

    # ---- 内部：连接 ----

    def _connect_and_run(self) -> None:
        try:
            b = self._open_b()
        except Exception as exc:  # 连接失败不是崩溃，进 Retrying
            logger.debug("连接失败：%s", exc)
            self._enter_retrying()
            return

        with self._lock:
            if self._stopping.is_set():
                _close_quietly(b)
                return
            self._b = b
            self._epoch += 1
            epoch = self._epoch
            pump = threading.Thread(
                target=self._pump_b_to_a,
                args=(b, epoch),
                name="tunnel-relay-b-to-a",
                daemon=True,
            )
            self._b_pumps.append(pump)
            self._b_ready.notify_all()

        self._set_state(TunnelState.RUNNING)
        pump.start()

    # ---- 内部：中继 ----

    def _pump_a_to_b(self) -> None:
        """虚拟串口 → 网络。与隧道同寿，跨重连存活。

        没有 B 侧可用时先等，不去读串口：让字节留在串口缓冲里，而不是
        读出来丢掉。读到字节后再取一次当前代的 B 侧——read() 可能阻塞
        很久，期间网络可能已经断过一次了。
        """
        while True:
            with self._lock:
                while self._b is None and not self._stopping.is_set():
                    self._b_ready.wait()
                if self._stopping.is_set():
                    return

            try:
                data = self._a.read()
            except Exception as exc:
                logger.debug("A 侧读取失败：%s", exc)
                self._shutdown_to_idle()
                return

            if not data:
                # A 侧（虚拟串口）关闭是隧道真正的终点
                self._shutdown_to_idle()
                return

            # 重新取当前代的 B 侧：这一等可能又跨过一次重连
            with self._lock:
                while self._b is None and not self._stopping.is_set():
                    self._b_ready.wait()
                if self._stopping.is_set():
                    return
                b = self._b
                epoch = self._epoch

            try:
                b.write(data)
            except Exception as exc:
                logger.debug("B 侧写入失败：%s", exc)
                self._enter_retrying(epoch)
                continue

            self._stats.record(a_to_b=True, size=len(data))
            if self._on_traffic is not None:
                self._on_traffic(Direction.SERIAL_TO_TCP, self._clock(), data)

    def _pump_b_to_a(self, b: Transport, epoch: int) -> None:
        """网络 → 虚拟串口。每条 B 侧传输一条，随它断开而结束。"""
        while not self._stopping.is_set():
            try:
                data = b.read()
            except Exception as exc:
                logger.debug("B 侧读取失败：%s", exc)
                self._enter_retrying(epoch)
                return

            if not data:
                self._enter_retrying(epoch)
                return

            try:
                self._a.write(data)
            except Exception as exc:
                logger.debug("A 侧写入失败：%s", exc)
                self._shutdown_to_idle()
                return

            self._stats.record(a_to_b=False, size=len(data))
            if self._on_traffic is not None:
                self._on_traffic(Direction.TCP_TO_SERIAL, self._clock(), data)

    # ---- 内部：状态迁移 ----

    def _enter_retrying(self, epoch: int | None = None) -> None:
        """进入 Retrying 并排一次重连。

        epoch 保证一次断线只被处理一次：B→A 中继与 A→B 中继可能同时
        发现网络没了，只有仍属于当前代的那一个能推动状态机。
        """
        with self._lock:
            if self._stopping.is_set():
                return
            if epoch is not None and epoch != self._epoch:
                return  # 这一代已经被处理过了
            if self._state is TunnelState.RETRYING:
                return
            b = self._b
            self._b = None
            self._b_pumps.clear()

        # 只关 B 侧。A 侧必须保持打开——这是关键约束。
        _close_quietly(b)

        self._set_state(TunnelState.RETRYING)

        with self._lock:
            if self._stopping.is_set():
                return
            self._retry_handle = self._schedule(self._retry_interval, self._retry)

    def _retry(self) -> None:
        """重连回调：由调度器在 3 秒后触发，失败会再排一次，无限。"""
        with self._lock:
            self._retry_handle = None
            if self._stopping.is_set():
                return

        self._stats.record_reconnect()
        self._set_state(TunnelState.CONNECTING)
        self._connect_and_run()

    def _shutdown_to_idle(self) -> None:
        """A 侧关闭导致的正常收尾。"""
        with self._lock:
            if self._stopping.is_set():
                return
            self._stopping.set()
            b = self._b
            self._b = None
            handle = self._retry_handle
            self._retry_handle = None
            self._b_ready.notify_all()

        _cancel(handle)
        _close_quietly(b)

        self._set_state(TunnelState.IDLE)


def _cancel(handle: object | None) -> None:
    if handle is None:
        return
    cancel = getattr(handle, "cancel", None)
    if cancel is not None:
        cancel()


def _close_quietly(transport: Transport | None) -> None:
    if transport is None:
        return
    try:
        transport.close()
    except Exception:  # 关闭失败不值得让隧道崩溃
        logger.debug("关闭传输时出错", exc_info=True)
