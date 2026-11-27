"""注入内容的构造：把用户填的文本变成要写进隧道的字节。

注入（见 GLOSSARY）是工具主动向隧道某侧写入字节，因此「用户到底想发
什么字节」必须在这里说清楚，而不是留给界面或传输层去猜：

- **ASCII**：原样发送文本，按 UTF-8 编码。仪表命令行普遍以 CRLF 结尾，
  但「原样」是默认语义，所以追加换行是一个显式选项而不是默认行为。
- **HEX**：把每两个十六进制数字折成一个字节，空格与换行（含制表符）作为
  分隔符忽略。**非法输入一律报错**——奇数长度、非十六进制字符都必须抛出
  带说明的 `InjectionFormatError`，绝不静默丢弃或补零，否则用户会对着
  「发出去了但设备没反应」排查很久。

本模块是纯函数，不依赖 Qt 也不依赖串口，因此边界可以逐条单测。
"""

from __future__ import annotations

import threading
from enum import Enum

from remote_serial_tool.core.observer import Direction

# 追加换行时用的字节。串口仪表普遍以 CRLF 结束一条命令行。
NEWLINE = b"\r\n"

# HEX 模式下被当作分隔符忽略的字符：空白（空格、制表符、换行、回车、换页）
_SEPARATORS = frozenset(" \t\r\n\v\f")

# 合法十六进制数字，大小写都收
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class InjectionFormat(Enum):
    """注入内容的解释方式。"""

    ASCII = "ASCII"
    HEX = "HEX"

    def __str__(self) -> str:
        return self.value


class InjectionFormatError(ValueError):
    """注入内容无法解释成字节。消息面向用户，直接显示在状态行上。

    继承 ValueError，调用方按 ValueError 兜底也能接住。
    """


class InjectionTarget(Enum):
    """注入写进哪一侧。

    两种目标的行为**必须**真的不同，这是注入功能的全部意义：

    - TUNNEL：直接写进 B 侧（TCP），不经过虚拟串口。第三方程序看不到，
      适合探测设备响应；
    - SERIAL：写进 A 侧，也就是工具占用的那一端虚拟串口。对端由第三方
      程序持有，因此它会读到这些字节，如同自己发出的一样。

    value 用简短的英文标识：界面下拉框存的就是它，服务层据此选边。
    """

    TUNNEL = "tunnel"
    SERIAL = "serial"

    @property
    def label(self) -> str:
        return _TARGET_LABELS[self]

    def __str__(self) -> str:
        return self.value


_TARGET_LABELS = {
    InjectionTarget.TUNNEL: "隧道",
    InjectionTarget.SERIAL: "虚拟串口",
}


class InjectionError(Exception):
    """这一次注入没能写出去。消息面向用户，直接显示在状态行上。

    与 InjectionFormatError 分开：那是「内容不对」，这是「此刻发不了」
    （未连接、TCP 侧正在重连、写失败）。用户要采取的补救动作完全不同。
    """


def reply_direction(target: InjectionTarget) -> Direction:
    """某个目标的注入，其回应会从哪个方向流回来。

    隧道注入的字节由远程端收到，设备回应从 TCP 回来（TCP→串口）；虚拟
    串口注入的字节由第三方程序读到，它的回应经串口进隧道（串口→TCP）。
    界面用这个对应关系把「回送」计数归到正确的那一格。
    """
    if target is InjectionTarget.TUNNEL:
        return Direction.TCP_TO_SERIAL
    if target is InjectionTarget.SERIAL:
        return Direction.SERIAL_TO_TCP
    raise InjectionError(f"未知的注入目标：{target}")


def parse_injection(
    text: str,
    fmt: InjectionFormat,
    *,
    append_newline: bool = False,
) -> bytes:
    """把注入文本解释成要写出的字节。

    `append_newline` 只在 ASCII 模式下有意义：HEX 模式里换行由字节自己
    表达，再追加就不是用户写的那串字节了。
    """
    if fmt is InjectionFormat.ASCII or fmt == InjectionFormat.ASCII.value:
        data = text.encode("utf-8")
        return data + NEWLINE if append_newline else data

    if fmt is InjectionFormat.HEX or fmt == InjectionFormat.HEX.value:
        return _parse_hex(text)

    raise InjectionFormatError(f"未知的注入模式：{fmt}")


def _parse_hex(text: str) -> bytes:
    """解析 HEX 文本。空格与换行忽略；其余非法字符立刻报错。"""
    digits: list[str] = []
    for char in text:
        if char in _SEPARATORS:
            continue
        if char not in _HEX_DIGITS:
            raise InjectionFormatError(
                f"HEX 模式只接受十六进制数字与空格换行，遇到了非法字符 {char!r}。"
            )
        digits.append(char)

    if len(digits) % 2 != 0:
        raise InjectionFormatError(
            f"HEX 模式的数字个数必须是偶数（每两个数字一个字节），"
            f"当前是 {len(digits)} 个，属于奇数长度。"
        )

    return bytes(int("".join(pair), 16) for pair in _pairs(digits))


def _pairs(digits: list[str]):
    for index in range(0, len(digits), 2):
        yield digits[index] + digits[index + 1]


# ---- 收发计数 ----


class InjectionCounters:
    """按目标分开的注入收发计数。

    TX（sent）是注入出去的字节，按目标分两格；RX（received）是回送进来的
    字节，按方向归到对应目标的格子里（见 reply_direction）。

    RX 无法归属到某一次注入——回应是连续字节流，中间可能夹着第三方程序
    或远程端自己发的东西。因此它统计的是「该目标对应的那一侧流过的字节」，
    这已经足够让用户判断「我发的命令有没有引起回应」。

    线程安全：累计发生在隧道中继线程（RX）与 GUI 线程（TX）两侧。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent = {target: 0 for target in InjectionTarget}
        self._received = {target: 0 for target in InjectionTarget}

    def record_sent(self, target: InjectionTarget, size: int) -> None:
        with self._lock:
            self._sent[target] += max(0, int(size))

    def record_received(self, direction: Direction, size: int) -> None:
        """按方向记 RX。方向不属于注入目标的对应关系时忽略。"""
        try:
            target = _target_for_direction(direction)
        except InjectionError:
            return
        with self._lock:
            self._received[target] += max(0, int(size))

    def sent(self, target: InjectionTarget) -> int:
        with self._lock:
            return self._sent[target]

    def received(self, target: InjectionTarget) -> int:
        with self._lock:
            return self._received[target]

    @property
    def sent_total(self) -> int:
        with self._lock:
            return sum(self._sent.values())

    @property
    def received_total(self) -> int:
        with self._lock:
            return sum(self._received.values())

    def reset(self) -> None:
        with self._lock:
            for target in InjectionTarget:
                self._sent[target] = 0
                self._received[target] = 0


# reply_direction 的反查：某个方向流回来的字节属于哪个目标
_DIRECTION_TARGETS = {
    Direction.TCP_TO_SERIAL: InjectionTarget.TUNNEL,
    Direction.SERIAL_TO_TCP: InjectionTarget.SERIAL,
}


def _target_for_direction(direction: Direction) -> InjectionTarget:
    target = _DIRECTION_TARGETS.get(direction)
    if target is None:
        raise InjectionError(f"未知的流量方向：{direction}")
    return target

