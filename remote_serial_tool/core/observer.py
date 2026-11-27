"""旁观：只读地描述隧道里两个方向流动的字节。

扇出逻辑（把流量分发给 UI 与文件）由消费者自行订阅回调实现，
本模块只定义方向枚举与流量回调的数据形状。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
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


def format_traffic_line(direction: Direction, timestamp: float, data: bytes) -> str:
    """把一段被旁观的字节排成一行流量文本。

    形状是 `[HH:MM:SS.mmm] 方向标记  HEX`。时间戳取本机时区——实验室电脑
    上看到的时刻应当就是墙上时钟。毫秒由整数运算得出，避免四舍五入写出
    `.1000`。
    """
    moment = datetime.fromtimestamp(timestamp)
    millis = moment.microsecond // 1000
    stamp = f"{moment:%H:%M:%S}.{millis:03d}"
    return f"[{stamp}] {direction.label}  {data.hex(' ').upper()}"
