"""虚拟串口后端的公共接缝：接口、数据类、命令执行与异常。

工具不绑定任何驱动的命令行细节。所有具体实现（com0com、HHD）都在
`Runner` 这一层之上工作——runner 把一条 argv 变成 (退出码, 输出)，
测试用假 runner 返回预设输出，于是命令行构造与输出解析都能脱离真机测。

两个后端共用的删除兜底流程与「找出刚建出来的那一对」也在这里：它们
和具体驱动的命令行无关，只依赖接口上的 `list_ports()` / `delete()`。
"""

from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# (exit_code, stdout+stderr)。注入点：真实实现跑子进程，测试给预设输出。
Runner = Callable[[list[str]], tuple[int, str]]

# 两个驱动的命令行工具（setupc.exe、rspcli.exe）都是 Console 子系统程序，
# 不加这个标志每调一次就闪一个黑色控制台窗口。只影响 Windows。
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


@dataclass(frozen=True, slots=True)
class VirtualPort:
    """一个虚拟串口对：两个互相连通的 COM 口。

    这是 ADR-0002 采纳的唯一拓扑——工具占一端，第三方程序占另一端。
    单口接命名管道的形态已被否决，所以 `peer` 不是可选的：两个后端
    （com0com、HHD）都成对创建，抽象层里不该能表示出单口。

    com_name 是工具面向用户的端口名（`"COM5"`），peer 是同一个端口对
    的另一端。device_ids 是驱动自己的标识（com0com 的 `CNCA0`/`CNCB0`），
    删除兜底时按它重试需要它；HHD 按端口号删除，这里留空。
    """

    com_name: str
    peer: str
    backend_name: str
    device_ids: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """端口对两端里有名字的那些，按工具端、对端的顺序。"""
        return tuple(name for name in (self.com_name, self.peer) if name)


class DriverError(RuntimeError):
    """驱动后端命令失败。携带原样输出，供 UI 直接展示而不吞成通用错误。"""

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
            lines.append(f"驱动后端输出:\n{self.output.strip()}")
        return "\n".join(lines)


class VirtualPortBackend(ABC):
    """虚拟串口驱动后端。所有实现都必须能在 Secure Boot 开启、不按 F7 的机器上工作。"""

    name: str

    @abstractmethod
    def probe(self) -> bool:
        """检测后端是否已安装可用。"""

    @abstractmethod
    def list_ports(self) -> list[VirtualPort]:
        """列出已有的虚拟串口对。"""

    @abstractmethod
    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建虚拟串口对。com_number 为 None 时由后端分配。"""

    @abstractmethod
    def delete(self, port: VirtualPort) -> None:
        """删除。失败时抛 DriverError，携带驱动原始输出。"""

    @abstractmethod
    def is_secure_boot_safe(self) -> bool:
        """该后端能否在 Secure Boot 开启且不按 F7 的前提下工作。"""


def describe_attempt(kind: str, command: list[str], exit_code: int, output: str) -> str:
    """把一次失败的删除尝试写成人能读的一行，保留驱动原样输出。"""
    detail = output.strip() or "(无输出)"
    return f"[{kind}] {' '.join(command[1:])} -> 退出码 {exit_code}: {detail}"


def locate_created(
    ports: Sequence[VirtualPort],
    before: set[tuple[str, str]],
    com_number: int | None,
    backend_name: str,
) -> VirtualPort:
    """从创建后的列表里找出刚建出来的那一对。

    列表复查失败或没发现新端口时都不算创建失败——驱动已经返回成功，
    只是事后观测不到。此时按请求的编号如实报告，而不是谎报失败让用户
    以为要重来一次（重来一次真的会多建一对）。

    `before` 是创建前的 `(com_name, peer)` 快照。
    """
    for port in reversed(list(ports)):
        if (port.com_name, port.peer) not in before:
            return port

    if com_number is not None:
        return VirtualPort(
            com_name=f"COM{com_number}",
            peer=f"COM{com_number + 1}",
            backend_name=backend_name,
        )
    if ports:
        return ports[-1]
    return VirtualPort(com_name="", peer="", backend_name=backend_name)


def delete_with_fallback(
    port: VirtualPort,
    commands: Sequence[list[str]],
    *,
    run: Runner,
    run_elevated: Runner,
    pair_is_gone: Callable[[], bool],
    attempts: list[str],
) -> None:
    """删除的兜底阶梯：先非提权诊断，再逐个提权重试，最后复查列表。

    顺序是有原因的：

    1. 非提权跑一遍，直接拿到驱动真实报错（语法错误 / 占用 / 权限）。
       工具已提权时这一步就够了。
    2. 逐个提权重试——每步都可能弹一次 UAC，所以只在真需要时走。
    3. 全部失败后复查列表，端口对已消失也视为成功。驱动可能删掉了却
       报了个错（或反之），以观测到的事实为准。

    `attempts` 由调用方持有，失败时汇总进 DriverError——它记录的是
    「诊断」与「提权」两轮每一次尝试，用户据此判断是权限还是占用。

    失败抛 DriverError，消息里汇总每一次尝试与驱动原样输出。
    """
    for command in commands:
        exit_code, output = run(command)
        if exit_code == 0:
            return
        attempts.append(describe_attempt("诊断", command, exit_code, output))

    last_exit = 1
    for command in commands:
        exit_code, output = run_elevated(command)
        if exit_code == 0:
            return
        last_exit = exit_code
        attempts.append(describe_attempt("提权", command, exit_code, output))

    if pair_is_gone():
        return

    raise DriverError(
        "删除虚拟串口对失败，已尝试：\n" + "\n".join(attempts),
        command=list(commands[-1]) if commands else [],
        exit_code=last_exit,
        output="\n".join(attempts),
    )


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

    工作目录设为可执行文件所在目录：com0com 的 `setupc.exe` 用**当前工作
    目录**去找同目录的 `setup.dll`，从别处调用会静默失败（退出码 1、无输出）。

    同时带上 `CREATE_NO_WINDOW`：两个驱动的命令行工具都是 Console 子系统
    程序，不这样每调一次都会闪一个黑色控制台窗口。
    """
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            check=False,
            cwd=executable_dir(command[0]),
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    output = decoder((completed.stdout or b"") + (completed.stderr or b""))
    return completed.returncode, output


def executable_dir(path: str) -> str | None:
    """可执行文件所在目录，用作子进程的工作目录。

    com0com 的 `setupc.exe` 靠当前工作目录找 `setup.dll`，所以调用它时
    必须把工作目录切到它自己所在的目录，否则会静默失败。路径无效时返回
    None，让 subprocess 沿用父进程的工作目录。
    """
    if not path:
        return None
    from pathlib import Path

    parent = Path(path).parent
    # 裸命令名（靠 PATH 解析）的 parent 是 "."，不是真正的目录，别塞给 cwd
    if not parent.name:
        return None
    try:
        return str(parent) if parent.is_dir() else None
    except OSError:
        return None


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
