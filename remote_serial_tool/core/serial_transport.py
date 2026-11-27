"""SerialTransport：把 pyserial 的端口包成隧道认识的 Transport。

隧道对 A 侧的要求是「read() 阻塞到有字节，返回 b'' 表示对端关闭」。
串口没有「对端关闭」这个概念——驱动板拔掉时端口仍然打开，只是没有数据。
因此串口的 read() 在超时后返回 b'' 时**不能**被当成关闭，这里改成轮询：
超时视为「暂时没数据」，继续等；只有端口真的关闭了才返回 b''。

关闭用 cancel_read() 打断阻塞中的 read()，而不是 close() 端口——按规格
的线程模型，串口读线程的退出方式是 cancel_read()。
"""

from __future__ import annotations

import logging
import threading

from remote_serial_tool.core.transport import Transport

logger = logging.getLogger(__name__)

# 单次 read() 的等待上限。小一点让关闭更及时，同时不至于空转。
READ_TIMEOUT_SECONDS = 0.1


def _open_with_serial_for_url(*, port: str, **options):
    """打开真实串口。

    serial_for_url() 的签名是 (url, **kwargs)，端口名是位置参数而不是
    `port=`，这里做一次适配，好让 SerialTransport 的调用方只写一份参数。
    """
    import serial

    return serial.serial_for_url(port, **options)


class SerialTransport(Transport):
    """一条物理串口传输。

    serial_factory 是打开端口的接缝：缺省用 serial.serial_for_url()，测试
    里换成返回内存端口的工厂，从而不必占用本机真实串口。
    """

    def __init__(self, serial_factory=None, **settings) -> None:
        self._settings = settings
        self._closed = threading.Event()
        if serial_factory is None:
            import serial

            # 规格要求用 serial_for_url() 而不是 Serial()，以便拿到 spy:// 等
            # 调试能力。它把端口名当位置参数，其余参数照旧。
            serial_factory = _open_with_serial_for_url
        self._serial = serial_factory(**settings)
        # 超时必须是有限值，否则 read() 无法被 cancel_read() 之外的事件打断
        if getattr(self._serial, "timeout", None) in (None, 0):
            self._serial.timeout = READ_TIMEOUT_SECONDS

    @property
    def settings(self) -> dict:
        return dict(self._settings)

    @property
    def port(self) -> str:
        return str(getattr(self._serial, "port", ""))

    @property
    def is_open(self) -> bool:
        return bool(getattr(self._serial, "is_open", False))

    def read(self) -> bytes:
        """阻塞到有字节可读。端口关闭或被取消时返回 b''。

        只按 in_waiting 精确读，绝不 read(size) 一个比缓冲区大的数：
        pyserial 在 Windows 上把 size 原样交给 ReadFile，缓冲区不足 size
        字节时 GetOverlappedResult 会一直等；HHD 的虚拟串口不兑现
        COMMTIMEOUTS，于是 read(16) 会永久阻塞（纯 pyserial 即可复现，
        与 Transport 无关）。精确读顺带避免了「等到凑够 size 才吐数据」
        带来的额外延迟。
        """
        while True:
            if self._closed.is_set():
                return b""
            try:
                waiting = int(getattr(self._serial, "in_waiting", 0) or 0)
                data = self._serial.read(max(1, waiting))
            except Exception as exc:
                # 端口被关掉/拔掉后 pyserial 抛 PortNotOpenError 等
                logger.debug("串口读取失败：%s", exc)
                return b""

            if data:
                return bytes(data)
            if self._closed.is_set():
                return b""
            # 超时：串口没有「对端关闭」，继续等下一轮

    def write(self, data: bytes) -> None:
        if self._closed.is_set():
            return
        self._serial.write(data)

    def close(self) -> None:
        """可重复调用。先打断阻塞中的 read()，再关端口。"""
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._serial.cancel_read()
        except Exception:
            logger.debug("cancel_read 失败", exc_info=True)
        try:
            self._serial.close()
        except Exception:
            logger.debug("关闭串口失败", exc_info=True)
