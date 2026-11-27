"""旁观：只读地描述隧道里两个方向流动的字节。

扇出逻辑（把流量分发给 UI 与文件）由消费者自行订阅回调实现，
本模块只定义方向枚举与流量回调的数据形状。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable


class Direction(Enum):
    """流量方向。

    SERIAL_TO_TCP 是串口侧流向网络侧，TCP_TO_SERIAL 反之。在客户端里
    串口侧就是虚拟串口对中工具占用的那一端（隧道里的 A 侧），网络侧
    就是 TCP 那一端（B 侧）。
    """

    SERIAL_TO_TCP = "串口→TCP"
    TCP_TO_SERIAL = "TCP→串口"

    @property
    def label(self) -> str:
        return self.value

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class TrafficEvent:
    """一段被中继的字节，带方向与旁观到它的时刻。"""

    direction: Direction
    timestamp: float
    data: bytes

    def __str__(self) -> str:
        return f"[{self.timestamp:.3f}] {self.direction} {self.data.hex(' ')}"


# 流量回调的签名：(direction, timestamp, data)
TrafficCallback = Callable[[Direction, float, bytes], None]
