"""SerialTransport 的契约：与 Transport 语义一致，且不把串口超时误当关闭。"""

from __future__ import annotations

import queue
import threading

import serial

from remote_serial_tool.core.serial_transport import SerialTransport
from remote_serial_tool.core.transport import Transport
from tests.fakes import wait_for


class FakeSerial:
    """一个假的 pyserial 端口：内存队列 + 可中断的阻塞读。"""

    def __init__(self, port: str = "COM_TEST") -> None:
        self.port = port
        self.is_open = True
        self.timeout = None  # 故意留空，让 SerialTransport 自己补
        self._inbox: queue.Queue[bytes] = queue.Queue()
        self.written: list[bytes] = []
        self.closed = 0
        self.cancelled = 0
        self._cancelled = threading.Event()
        self.read_after_close = 0
        self.requested_sizes: list[int] = []

    # ---- pyserial 的四个操作 ----

    @property
    def in_waiting(self) -> int:
        return 0 if self._inbox.empty() else len(self._peek())

    def _peek(self) -> bytes:
        try:
            item = self._inbox.queue[0]  # type: ignore[attr-defined]
        except IndexError:
            return b""
        return item if isinstance(item, bytes) else b""

    def read(self, size: int = 1) -> bytes:
        if not self.is_open:
            self.read_after_close += 1
            raise serial.SerialException("Attempting to use a port that is not open")
        self.requested_sizes.append(size)
        if self._cancelled.is_set():
            self._cancelled.clear()
            return b""  # cancel_read() 的效果就是立刻返回
        try:
            return self._inbox.get(timeout=self.timeout or 0.05)
        except queue.Empty:
            return b""  # 超时

    def write(self, data: bytes) -> None:
        if not self.is_open:
            raise serial.SerialException("Attempting to use a port that is not open")
        self.written.append(data)

    def cancel_read(self) -> None:
        self.cancelled += 1
        self._cancelled.set()

    def close(self) -> None:
        self.closed += 1
        self.is_open = False

    # ---- 测试驱动 ----

    def feed(self, data: bytes) -> None:
        self._inbox.put(data)


def _transport(fake: FakeSerial) -> SerialTransport:
    return SerialTransport(serial_factory=lambda **_: fake, port="COM_TEST")


def test_serial_transport_satisfies_the_abstraction():
    fake = FakeSerial()
    assert isinstance(_transport(fake), Transport)


def test_a_finite_timeout_is_forced_so_reads_can_be_interrupted():
    fake = FakeSerial()

    _transport(fake)

    assert fake.timeout and fake.timeout > 0


def test_settings_reach_the_serial_factory():
    seen: dict = {}

    def factory(**kwargs):
        seen.update(kwargs)
        return FakeSerial()

    SerialTransport(serial_factory=factory, port="COM3", baudrate=9600, timeout=0.1)

    assert seen == {"port": "COM3", "baudrate": 9600, "timeout": 0.1}


def test_bytes_fed_to_the_port_come_out_of_read():
    fake = FakeSerial()
    transport = _transport(fake)

    fake.feed(b"\xaa\x55")

    assert transport.read() == b"\xaa\x55"


def test_a_read_timeout_is_not_a_close_signal():
    """串口超时返回 b''，但那不代表对端关闭——必须继续等。"""
    fake = FakeSerial()
    transport = _transport(fake)
    result: list[bytes] = []
    thread = threading.Thread(target=lambda: result.append(transport.read()), daemon=True)
    thread.start()

    assert wait_for(lambda: fake.read_after_close == 0)
    assert thread.is_alive(), "串口超时被误当成了关闭信号"

    fake.feed(b"late")
    assert wait_for(lambda: result == [b"late"])
    thread.join(timeout=2.0)


def test_read_asks_for_exactly_what_is_buffered():
    """绝不 read(size) 一个比缓冲区大的数。

    pyserial 在 Windows 上把 size 原样交给 ReadFile；缓冲区不足 size 字节
    时 GetOverlappedResult 会一直等，而 HHD 的虚拟串口不兑现 COMMTIMEOUTS，
    于是 read(16) 永久阻塞。这条断言守住那个坑。
    """
    fake = FakeSerial()
    transport = _transport(fake)
    fake.feed(b"abc")

    assert transport.read() == b"abc"

    assert fake.requested_sizes == [3], (
        f"读请求的字节数应当等于缓冲区里的字节数，实际是 {fake.requested_sizes}"
    )


def test_write_passes_bytes_through():
    fake = FakeSerial()
    transport = _transport(fake)

    transport.write(b"\x01\x02")

    assert fake.written == [b"\x01\x02"]


def test_close_cancels_the_pending_read_then_closes_the_port():
    fake = FakeSerial()
    transport = _transport(fake)
    result: list[bytes] = []
    thread = threading.Thread(target=lambda: result.append(transport.read()), daemon=True)
    thread.start()

    transport.close()
    thread.join(timeout=2.0)

    assert result == [b""], "关闭后阻塞中的 read() 没有返回"
    assert fake.cancelled >= 1
    assert fake.closed == 1


def test_close_is_idempotent():
    fake = FakeSerial()
    transport = _transport(fake)

    transport.close()
    transport.close()

    assert fake.closed == 1


def test_read_after_close_returns_eof_without_touching_the_port():
    fake = FakeSerial()
    transport = _transport(fake)
    transport.close()

    assert transport.read() == b""
    assert fake.read_after_close == 0


def test_a_vanished_port_reads_as_eof_instead_of_raising():
    fake = FakeSerial()
    transport = _transport(fake)
    fake.is_open = False  # 设备被拔掉

    assert transport.read() == b""


def test_write_after_close_is_a_no_op():
    fake = FakeSerial()
    transport = _transport(fake)
    transport.close()

    transport.write(b"ignored")

    assert fake.written == []


def test_port_name_is_exposed_for_the_status_line():
    assert _transport(FakeSerial("COM7")).port == "COM7"


def test_the_default_factory_opens_through_serial_for_url():
    """真实 pyserial 的 serial_for_url() 把端口名当位置参数，不是 port=。"""
    from remote_serial_tool.core import serial_transport

    calls: list[tuple] = []

    class _StubSerial:
        def __init__(self) -> None:
            self.timeout = 0.05
            self.port = "COM_TEST"

    def fake_for_url(url, **kwargs):
        calls.append((url, kwargs))
        return _StubSerial()

    original = serial.serial_for_url
    serial.serial_for_url = fake_for_url
    try:
        transport = SerialTransport(port="COM_TEST", baudrate=9600)
    finally:
        serial.serial_for_url = original

    assert calls == [("COM_TEST", {"baudrate": 9600})]
    assert transport.port == "COM_TEST"
    assert serial_transport._open_with_serial_for_url is not None
