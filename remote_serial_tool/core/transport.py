"""传输抽象——隧道与外界之间唯一的接缝。

隧道只认识三个操作：读、写、关。真实实现（串口、TCP）与测试用的内存
实现在这一层之下可以互换，因此隧道的全部行为都能在不碰真实 I/O 的
前提下被测出来。
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class Transport(ABC):
    """一条字节通路的一端。

    read() 阻塞直到有字节可读。对端关闭时返回空 bytes——这是唯一的
    关闭信号，因此 read() 永远不返回空 bytes 来表示「暂时没数据」。
    """

    @abstractmethod
    def read(self) -> bytes:
        """阻塞读取一段字节；返回 b"" 表示对端已关闭。"""

    @abstractmethod
    def write(self, data: bytes) -> None:
        """写出字节。空 bytes 是合法的空写入，不是关闭信号。"""

    @abstractmethod
    def close(self) -> None:
        """关闭本端。可重复调用。"""
