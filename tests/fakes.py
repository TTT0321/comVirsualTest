"""测试用的内存传输、虚拟时钟与假命令执行器。

这些替身让隧道的全部行为可以在不碰真实串口、不碰真实 socket、
不真的等 3 秒的前提下被测出来；驱动后端同理——假 runner 返回预设
的控制台输出，命令行构造与输出解析就都能脱离真机测。
"""

from __future__ import annotations

import queue
import threading
import time

from remote_serial_tool.core.transport import Transport

_EOF = object()


class FakeTransport(Transport):
    """一条内存传输。

    对端通过 push() 喂字节，通过 written_bytes() 读走本端写出的字节。
    read() 在独立队列上阻塞，语义与真实传输一致：
    有字节时返回该字节，对端关闭后返回 b""。
    """

    def __init__(self, name: str = "fake") -> None:
        self.name = name
        self._inbox: queue.Queue[object] = queue.Queue()
        self.written: list[bytes] = []
        self._written_lock = threading.Lock()
        self.close_calls = 0
        self._closed = threading.Event()
        self.read_error: BaseException | None = None
        self.write_error: BaseException | None = None
        self.empty_writes = 0

    # ---- Transport 的三个操作 ----

    def read(self) -> bytes:
        if self.read_error is not None:
            raise self.read_error
        item = self._inbox.get()
        if item is _EOF:
            # 关闭信号是粘性的：后续 read() 继续返回 b""
            self._inbox.put(_EOF)
            return b""
        return item  # type: ignore[return-value]

    def write(self, data: bytes) -> None:
        if self.write_error is not None:
            raise self.write_error
        with self._written_lock:
            self.written.append(data)
            if not data:
                self.empty_writes += 1

    def close(self) -> None:
        self.close_calls += 1
        self._closed.set()
        self._inbox.put(_EOF)

    # ---- 测试驱动用 ----

    @property
    def is_closed(self) -> bool:
        return self._closed.is_set()

    def push(self, data: bytes) -> None:
        """模拟对端发来字节。空字节被忽略——它不是关闭信号。"""
        if not data:
            return
        self._inbox.put(data)

    def push_eof(self) -> None:
        """模拟对端关闭。"""
        self._inbox.put(_EOF)

    def written_bytes(self) -> bytes:
        with self._written_lock:
            return b"".join(self.written)


class VirtualClock:
    """可手动推进的时钟，替代 time.monotonic()。"""

    def __init__(self, start: float = 0.0) -> None:
        self._now = start

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


class _Handle:
    def __init__(self, scheduler: "ManualScheduler", token: object) -> None:
        self._scheduler = scheduler
        self._token = token

    def cancel(self) -> None:
        self._scheduler.cancel(self._token)


class ManualScheduler:
    """可手动触发的定时器，替代 threading.Timer。

    记录每次调度的到期时刻与回调，由测试决定何时到期。
    """

    def __init__(self, clock: VirtualClock) -> None:
        self._clock = clock
        self._pending: list[tuple[float, object, object]] = []
        self._cancelled: set[object] = set()
        self._lock = threading.Lock()

    def call_later(self, delay: float, callback):
        token = object()
        with self._lock:
            self._pending.append((self._clock.now() + delay, token, callback))
        return _Handle(self, token)

    # 隧道的 scheduler 接缝就是这个签名，让调度器本身可调用
    __call__ = call_later

    def pending_count(self) -> int:
        with self._lock:
            return sum(1 for _, token, _ in self._pending if token not in self._cancelled)

    def pending_delays(self) -> list[float]:
        """距离到期还差多少秒，按先后排序。"""
        now = self._clock.now()
        with self._lock:
            return sorted(
                when - now for when, token, _ in self._pending if token not in self._cancelled
            )

    def run_due(self) -> int:
        """触发所有已到期的回调，返回触发个数。"""
        fired = 0
        while True:
            with self._lock:
                due = [
                    (when, token, callback)
                    for when, token, callback in self._pending
                    if when <= self._clock.now() and token not in self._cancelled
                ]
                if not due:
                    return fired
                due.sort(key=lambda item: item[0])
                when, token, callback = due[0]
                self._pending.remove((when, token, callback))
            callback()
            fired += 1

    def advance_and_run(self, seconds: float) -> int:
        self._clock.advance(seconds)
        return self.run_due()

    def cancel(self, token: object) -> None:
        with self._lock:
            self._cancelled.add(token)


def wait_for(predicate, timeout: float = 2.0) -> bool:
    """轮询等待条件成立，用于等待后台中继线程推进状态。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.001)
    return predicate()


class FakeRunner:
    """假的命令执行器：记录每条命令，按预设返回 (退出码, 输出)。

    驱动后端的 runner 接缝就是这个签名，所以这里可以直接当 runner 用。
    预设按调用顺序消费，用完后一律返回 `default`。这样测试只需写下
    关心的那几步的输出，不必为每条命令都铺一条预设。
    """

    def __init__(
        self,
        responses: list[tuple[int, str]] | None = None,
        default: tuple[int, str] = (0, ""),
    ) -> None:
        self.commands: list[list[str]] = []
        self.default = default
        self._responses = list(responses or [])

    def __call__(self, command: list[str]) -> tuple[int, str]:
        self.commands.append(list(command))
        if self._responses:
            return self._responses.pop(0)
        return self.default

    # ---- 断言辅助 ----

    def argv_list(self) -> list[list[str]]:
        """每条命令去掉可执行文件路径后的参数，便于断言命令构造。"""
        return [command[1:] for command in self.commands]

    def verbs(self) -> list[str]:
        """每条命令的第一个参数（`list` / `install` / `remove`）。"""
        return [command[1] for command in self.commands if len(command) > 1]

    def remove_targets(self) -> list[str]:
        """所有 `remove` 命令的目标，按尝试顺序。"""
        return [command[2] for command in self.commands if command[1:2] == ["remove"]]

    def reset(self) -> None:
        self.commands.clear()

