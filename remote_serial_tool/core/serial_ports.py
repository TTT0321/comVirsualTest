"""物理串口的枚举与参数映射。

串口参数在界面上是给人看的字符串（`None` / `1.5`），在 pyserial 里是
常量与浮点数。两套词汇之间的翻译集中在这里，这样界面不必知道 pyserial
的常量，测试也不必打开真实端口。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

import serial

# 下拉框的候选项。与 v5 保持一致，便于对照。
BAUDRATES: tuple[int, ...] = (
    9600,
    19200,
    38400,
    57600,
    115200,
    230400,
    460800,
    921600,
)
BYTESIZES: tuple[int, ...] = (5, 6, 7, 8)
PARITIES: tuple[str, ...] = ("None", "Even", "Odd", "Mark", "Space")
STOPBITS: tuple[str, ...] = ("1", "1.5", "2")

PARITY_TO_CONSTANT = {
    "None": serial.PARITY_NONE,
    "Even": serial.PARITY_EVEN,
    "Odd": serial.PARITY_ODD,
    "Mark": serial.PARITY_MARK,
    "Space": serial.PARITY_SPACE,
}

STOPBITS_TO_CONSTANT = {
    "1": serial.STOPBITS_ONE,
    "1.5": serial.STOPBITS_ONE_POINT_FIVE,
    "2": serial.STOPBITS_TWO,
}

# 配置里存的是 pyserial 的单字母常量（与 v5 一致），界面上显示的是全名。
_CONFIG_PARITY = {name: code for name, code in PARITY_TO_CONSTANT.items()}
_PARITY_FROM_CONFIG = {code: name for name, code in _CONFIG_PARITY.items()}
_STOPBITS_FROM_CONFIG = {str(value): name for name, value in STOPBITS_TO_CONSTANT.items()}


def parity_from_config(value: object) -> str:
    """配置里的 `N`/`E`/`O`/`M`/`S` → 界面上的 `None`/`Even`/..."""
    return _PARITY_FROM_CONFIG.get(str(value or ""), "None")


def parity_to_config(name: str) -> str:
    """界面上的 `None`/`Even`/... → 配置里的 `N`/`E`/..."""
    return PARITY_TO_CONSTANT.get(name, serial.PARITY_NONE)


def stopbits_from_config(value: object) -> str:
    """配置里的 1 / 1.5 / 2 → 界面上的 `1` / `1.5` / `2`。"""
    return _STOPBITS_FROM_CONFIG.get(str(value), "1")


def stopbits_to_config(name: str) -> float:
    """界面上的 `1` / `1.5` / `2` → 配置里的 1 / 1.5 / 2。"""
    return STOPBITS_TO_CONSTANT.get(name, serial.STOPBITS_ONE)


@dataclass(frozen=True, slots=True)
class SerialPortInfo:
    """系统里的一个物理串口。"""

    device: str
    description: str = ""

    def __str__(self) -> str:
        return f"{self.device} — {self.description}" if self.description else self.device


@dataclass(frozen=True, slots=True)
class SerialSettings:
    """打开一个物理串口所需的全部参数。"""

    device: str
    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "None"
    stopbits: str = "1"

    def __post_init__(self) -> None:
        if not self.device:
            raise ValueError("串口名不能为空")
        if self.parity not in PARITY_TO_CONSTANT:
            raise ValueError(f"未知的校验位：{self.parity}")
        if self.stopbits not in STOPBITS_TO_CONSTANT:
            raise ValueError(f"未知的停止位：{self.stopbits}")

    @property
    def parity_constant(self) -> str:
        return PARITY_TO_CONSTANT[self.parity]

    @property
    def stopbits_constant(self) -> float:
        return STOPBITS_TO_CONSTANT[self.stopbits]

    def describe(self) -> str:
        """人读的一行参数摘要，例如 `COM3 115200 8/N/1`。"""
        return (
            f"{self.device} {self.baudrate} "
            f"{self.bytesize}/{self.parity[0]}/{self.stopbits}"
        )


def _default_source() -> Sequence:
    from serial.tools import list_ports

    return list_ports.comports()


class SerialPortError(Exception):
    """打开物理串口失败的基类。消息面向用户，不携带原始 traceback。"""


class SerialPortBusyError(SerialPortError):
    """串口被其他程序占用——端口冲突，不是工具故障。"""


class SerialPortMissingError(SerialPortError):
    """串口不存在，或设备已拔出。"""


# Win32 错误码：5 = 拒绝访问，32 = 共享冲突（另一个程序已占用）。
_BUSY_WINERRORS = (5, 32)
# Win32 错误码：2 = 找不到文件，3 = 找不到路径。
_MISSING_WINERRORS = (2, 3)


def _embedded_winerror(text: str) -> int | None:
    """从 `... PermissionError(13, '拒绝访问。', None, 5)` 这类消息里取出末尾的 Win32 码。

    pyserial 把 Win32 错误对象塞进消息字符串，而不是挂在 errno/winerror 上，
    所以只能解析文本。
    """
    marker = text.rfind(",")
    if marker < 0:
        return None
    tail = text[marker + 1 :].strip()
    if not tail or not tail.rstrip(")").strip().isdigit():
        return None
    return int(tail.rstrip(")").strip())


def classify_open_error(device: str, exc: BaseException) -> SerialPortError:
    """把 pyserial 的原始异常翻译成面向用户的串口错误。

    「被占用」必须与「不存在」区分开：前者让用户去关掉别的程序，后者让
    用户去检查设备是否插好。原始异常保留为 __cause__ 供排查。
    """
    raw = str(exc)
    winerror = _embedded_winerror(raw)

    busy = (
        winerror in _BUSY_WINERRORS
        or "PermissionError" in raw
        or "拒绝访问" in raw
        or "Access is denied" in raw
        or "already open" in raw
    )
    if busy:
        error: SerialPortError = SerialPortBusyError(
            f"串口 {device} 被其他程序占用（端口冲突）。"
            "请关闭占用它的程序后重试。"
        )
    elif winerror in _MISSING_WINERRORS or "FileNotFoundError" in raw:
        error = SerialPortMissingError(
            f"串口 {device} 不存在或已被拔出。请刷新端口列表后重新选择。"
        )
    else:
        error = SerialPortError(f"无法打开串口 {device}：{raw}")

    error.__cause__ = exc
    return error



def enumerate_ports(
    source: Callable[[], Iterable] | None = None,
) -> list[SerialPortInfo]:
    """枚举系统串口。

    source 是注入接缝：缺省用 serial.tools.list_ports.comports()，测试里
    换成返回固定条目的函数，从而不必依赖本机装了什么。
    """
    provider = source if source is not None else _default_source
    try:
        entries = provider()
    except Exception:  # 枚举失败不该让界面起不来
        return []

    ports: list[SerialPortInfo] = []
    for entry in entries:
        device = getattr(entry, "device", None)
        if not device:
            continue
        description = getattr(entry, "description", "") or ""
        ports.append(SerialPortInfo(device=str(device), description=str(description)))
    return ports
