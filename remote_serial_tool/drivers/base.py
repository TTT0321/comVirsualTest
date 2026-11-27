"""虚拟串口后端的公共接缝：接口、数据类、命令执行与异常。

工具不绑定任何驱动的命令行细节。所有具体实现（com0com、HHD）都在
`Runner` 这一层之上工作——runner 把一条 argv 变成 (退出码, 输出)，
测试用假 runner 返回预设输出，于是命令行构造与输出解析都能脱离真机测。
"""

from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Callable

# (exit_code, stdout+stderr)。注入点：真实实现跑子进程，测试给预设输出。
Runner = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class VirtualPort:
    """一个虚拟串口及其对端。纯数据，不携带任何驱动实现。

    com_name 是工具面向用户的端口名（`"COM5"`）。peer 是对端 COM 名，
    单口接管道模式下为 None。device_ids 是驱动自己的设备名（com0com 的
    `CNCA0`/`CNCB0`），删除兜底时按设备名重试需要它。
    """

    com_name: str
    backend_name: str
    peer: str | None = None
    device_ids: tuple[str, ...] = ()


class DriverError(RuntimeError):
    """驱动命令失败。携带驱动原样输出，供 UI 直接展示而不吞成通用错误。"""

    def __init__(
        self,
        message: str,
        *,
        command: list[str] | None = None,
        exit_code: int | None = None,
        output: str = "",
    ) -> None:
        self.command = list(command or [])
        self.exit_code = exit_code
        self.output = output
        super().__init__(self._compose(message))

    def _compose(self, message: str) -> str:
        lines = [message]
        if self.exit_code is not None:
            lines.append(f"退出码: {self.exit_code}")
        if self.output.strip():
            lines.append(f"驱动输出:\n{self.output.strip()}")
        return "\n".join(lines)


class VirtualPortBackend(ABC):
    """虚拟串口后端。所有实现都必须能在 Secure Boot 开启、不按 F7 的机器上工作。"""

    name: str
    requires_elevation: bool

    @abstractmethod
    def probe(self) -> bool:
        """检测后端是否已安装可用。"""

    @abstractmethod
    def list_ports(self) -> list[VirtualPort]:
        """列出已有的虚拟串口（及其对端）。"""

    @abstractmethod
    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建虚拟串口。com_number 为 None 时由后端分配。"""

    @abstractmethod
    def delete(self, port: VirtualPort) -> None:
        """删除。失败时抛 DriverError，携带驱动原始输出。"""

    @abstractmethod
    def is_secure_boot_safe(self) -> bool:
        """该后端能否在 Secure Boot 开启且不按 F7 的前提下工作。"""


def decode_console(raw: bytes) -> str:
    """解码 Windows 控制台输出。

    中文 Windows 上 setupc 按 OEM 代码页（GBK）输出，不是 UTF-8。
    替换非法字节而不是抛异常——错误信息再残缺也比丢掉好。
    """
    return raw.decode("gbk", errors="replace")


def run_subprocess(
    command: list[str],
    *,
    timeout: float = 30.0,
    decoder: Callable[[bytes], str] = decode_console,
) -> tuple[int, str]:
    """真实 runner：跑一条子进程，合并 stdout 与 stderr 并按 `decoder` 解码。

    只用于不需要提权的命令（`list`、非提权诊断 `remove`）。需要提权的
    命令走 `drivers/elevation.py` 的 ShellExecuteExW 路径。

    `decoder` 默认按 GBK（中文 Windows 的 OEM 代码页）解；HHD 的
    `rspcli` 可能输出 UTF-8，它自带一个先试 UTF-8 的解码器。
    """
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    output = decoder((completed.stdout or b"") + (completed.stderr or b""))
    return completed.returncode, output


def executable_exists(path: str) -> bool:
    """可执行文件是否存在。路径为空或指到目录时一律算不存在。"""
    if not path:
        return False
    from pathlib import Path

    candidate = Path(path)
    try:
        return candidate.is_file()
    except OSError:
        return False


def is_windows() -> bool:
    return sys.platform == "win32"
