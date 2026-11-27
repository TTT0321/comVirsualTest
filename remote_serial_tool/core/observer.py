"""旁观：只读地描述隧道里两个方向流动的字节。

扇出逻辑（把流量分发给 UI 与文件）由消费者自行订阅回调实现，
本模块只定义方向枚举、显示模式与流量回调的数据形状。

「字节怎么解释成文本」和「哪个方向显不显示」都是纯函数/纯数据，放在
这里而不是界面里，因此三种显示模式与方向开关都能脱离 Qt 单测。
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


class DisplayMode(Enum):
    """旁观字节的显示模式（spec 用户故事 19）。

    ASCII 只适合文本协议，HEX 适合二进制，HEX+ASCII 两者并排——分析
    二进制协议时既能看到字节值，又能一眼认出里面夹着的可打印文本。
    """

    ASCII = "ASCII"
    HEX = "HEX"
    HEX_ASCII = "HEX+ASCII"

    @property
    def label(self) -> str:
        return self.value

    def __str__(self) -> str:
        return self.value


# 默认仍是 HEX：它不丢信息，也是本工具此前的唯一模式。
DEFAULT_DISPLAY_MODE = DisplayMode.HEX

# ASCII 里不可打印的字节统一显示成这个占位符，保证一行对应一段字节
# 而不是把控制字符直接塞进日志视图。
_NON_PRINTABLE = "."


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


def ascii_text(data: bytes) -> str:
    """把字节渲染成可打印 ASCII。不可打印字节替换成 `.`。

    替换而不是丢弃：长度与位置要能和同一段字节的 HEX 对照，否则用户
    没法判断某个字段到底占了几个字节。
    """
    return "".join(
        chr(byte) if 0x20 <= byte <= 0x7E else _NON_PRINTABLE for byte in data
    )


def format_traffic_line(
    direction: Direction,
    timestamp: float,
    data: bytes,
    mode: DisplayMode = DEFAULT_DISPLAY_MODE,
) -> str:
    """把一段被旁观的字节排成一行流量文本。

    形状是 `[HH:MM:SS.mmm] 方向标记  内容`，内容随 `mode` 变化：

    - ASCII：`|AT+GMR|`
    - HEX：`41 54 2B 47 4D 52`
    - HEX+ASCII：`41 54 2B 47 4D 52  |AT+GMR|`

    时间戳取本机时区——实验室电脑上看到的时刻应当就是墙上时钟。毫秒由
    整数运算得出，避免四舍五入写出 `.1000`。
    """
    moment = datetime.fromtimestamp(timestamp)
    millis = moment.microsecond // 1000
    stamp = f"{moment:%H:%M:%S}.{millis:03d}"
    return f"[{stamp}] {direction.label}  {format_payload(data, mode)}"


def format_payload(data: bytes, mode: DisplayMode = DEFAULT_DISPLAY_MODE) -> str:
    """按显示模式渲染字节本身，不含时间戳与方向标记。

    单独拆出来是因为 HEX+ASCII 要同时给出两种形态，而保存到文件的行
    与界面上的行必须是同一段文本。
    """
    if mode is DisplayMode.ASCII:
        return f"|{ascii_text(data)}|"

    hex_text = data.hex(" ").upper()
    if mode is DisplayMode.HEX_ASCII:
        return f"{hex_text}  |{ascii_text(data)}|"
    if mode is DisplayMode.HEX:
        return hex_text
    raise ValueError(f"未知的显示模式：{mode!r}")


@dataclass
class TrafficDisplay:
    """流量区的显示设置：字节怎么解释、每个方向显不显示。

    纯数据 + 纯函数，不依赖 Qt。界面只负责把开关接到这几个字段上，
    再把 `format()` 的输出交给日志视图。
    """

    mode: DisplayMode = DEFAULT_DISPLAY_MODE
    show_serial_to_tcp: bool = True
    show_tcp_to_serial: bool = True

    def shows(self, direction: Direction) -> bool:
        """这个方向的流量当前是否要显示。"""
        if direction is Direction.SERIAL_TO_TCP:
            return self.show_serial_to_tcp
        return self.show_tcp_to_serial

    def set_shown(self, direction: Direction, shown: bool) -> None:
        if direction is Direction.SERIAL_TO_TCP:
            self.show_serial_to_tcp = bool(shown)
        else:
            self.show_tcp_to_serial = bool(shown)

    def format(self, direction: Direction, timestamp: float, data: bytes) -> str | None:
        """一行显示文本；该方向被关掉时返回 None（不显示，也不进日志）。"""
        if not self.shows(direction):
            return None
        return format_traffic_line(direction, timestamp, data, self.mode)
