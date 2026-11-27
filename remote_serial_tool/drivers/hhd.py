"""HHD Software（Virtual Serial Port Tools）后端。

HHD 的命令行细节只出现在这个文件里。`rspcli.exe` 的 manifest 声明
`requireAdministrator`，非管理员连进程都起不来（Windows 直接报
`The requested operation requires elevation`），所以：

- **列举**走普通 runner——它需要捕获 stdout，而 `ShellExecuteExW` 那条
  提权路径不接管道。工具本身按 manifest 以管理员启动，正常运行下这条
  路径是通的；未提权时给出明确提示，不假装端口列表是空的。
- **创建 / 删除**走提权 runner，和 com0com 一致：失败时至少要能拿到
  真实退出码（HRESULT）。

`rspcli` 没有 `-status` 动词，只有 `-list`；端口是否真的可用只能靠
`-list` 复查或枚举 `HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM`。
"""

from __future__ import annotations

import re

from remote_serial_tool.drivers.base import (
    DriverError,
    Runner,
    VirtualPort,
    VirtualPortBackend,
    executable_exists,
    run_subprocess,
)
from remote_serial_tool.drivers.elevation import run_elevated

# 一行端口对：`COM8 <-> COM9`。计数头、提示语、报错都不匹配，直接跳过。
_BRIDGE_LINE = re.compile(r"^\s*(COM\d+)\s*<->\s*(COM\d+)\s*$", re.IGNORECASE)

# 端口号：`COM8` 或裸 `8`。
_PORT_NUMBER = re.compile(r"^(?:COM)?(\d+)$", re.IGNORECASE)

# 未提权时 rspcli 起不来的几种表现：WinError 740、英文与中文提示。
_ELEVATION_HINTS = (
    "requires elevation",
    "请求的操作需要提升",
    "需要提升",
    "winerror 740",
    "error=740",
)


def decode_hhd_output(raw: bytes) -> str:
    """解码 `rspcli` 的控制台输出。

    HHD 是国际化产品：同一条命令在中文系统上可能给 GBK，在英文系统或
    被重定向时给 UTF-8。先按 UTF-8 严格解，失败再退回 GBK 并替换坏字节
    ——两者都试过之后不该还有「因为编码猜错就丢掉整段报错」的情况。
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def run_rspcli(command: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
    """真实 runner：跑一条 `rspcli` 命令，合并 stdout 与 stderr。

    只用于已经提权的进程里（工具自身以管理员启动）——`rspcli` 不允许
    非管理员启动，普通子进程在未提权时会失败在创建进程这一步。
    输出按 `decode_hhd_output` 解（先 UTF-8 再 GBK）。
    """
    return run_subprocess(command, timeout=timeout, decoder=decode_hhd_output)


def _looks_like_missing_elevation(output: str) -> bool:
    lowered = output.lower()
    return any(hint in lowered for hint in _ELEVATION_HINTS)


class HhdBackend(VirtualPortBackend):
    """HHD Software Virtual Serial Port Tools（`rspcli.exe`）实现。

    HHD 的驱动是 UMDF 2 用户态驱动、有正规签名，不受 2026-04 撤销
    交叉签名信任的策略影响，因此在 Secure Boot 开启、不按 F7 的机器上
    也能工作，`is_secure_boot_safe()` 恒为 True。
    """

    name = "hhd"
    requires_elevation = True

    def __init__(
        self,
        rspcli_path: str = "",
        *,
        runner: Runner | None = None,
        elevated_runner: Runner | None = None,
    ) -> None:
        self.rspcli_path = rspcli_path
        self._run = runner or run_rspcli
        self._run_elevated = elevated_runner

    # ---- 接口实现 ----

    def probe(self) -> bool:
        """rspcli.exe 存在即视为已安装。不执行任何命令。"""
        return executable_exists(self.rspcli_path)

    def list_ports(self) -> list[VirtualPort]:
        """解析 `rspcli -list bridge`。

        输出是「N local bridges configured on this computer:」加每对一行
        `COMx <-> COMy`。没有端口对时只有计数头，解析结果就是空列表。
        """
        return self._parse_bridges(self._list_raw())

    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建一对虚拟串口。

        com_number 给定时申请 `--bridge-ports n,n+1`；为 None 时省掉这个
        参数，由驱动自行分配。成功后复查 `-list` 拿到驱动实际给的名字。
        """
        rspcli = self._require_rspcli()
        before = self._known_pairs()

        args = ["-create", "bridge"]
        if com_number is not None:
            args += ["--bridge-ports", f"{com_number},{com_number + 1}"]
        self._elevated(rspcli, args, action="创建虚拟串口对")

        return self._locate_created(before, com_number)

    def delete(self, port: VirtualPort) -> None:
        """按端口号删除整对桥（`rspcli -delete N`，不是设备名）。

        先做一次非提权尝试：工具已提权时这一步就能拿到驱动真实报错
        （HRESULT + 原文）；未提权时它会失败在启动阶段，随后提权重试。
        提权尝试仍失败则复查 `-list`——端口对已经不在也算成功。
        """
        rspcli = self._require_rspcli()
        number = self._port_number(port)
        command = [rspcli, "-delete", number]
        attempts: list[str] = []

        exit_code, output = self._run(command)
        if exit_code == 0:
            return
        attempts.append(_describe_attempt("诊断", command, exit_code, output))

        runner = self._run_elevated or run_elevated
        exit_code, output = runner(command)
        if exit_code == 0:
            return
        attempts.append(_describe_attempt("提权", command, exit_code, output))

        if self._pair_is_gone(port):
            return

        raise DriverError(
            "删除虚拟串口对失败，已尝试：\n" + "\n".join(attempts),
            command=command,
            exit_code=exit_code,
            output="\n".join(attempts),
        )

    def is_secure_boot_safe(self) -> bool:
        return True

    # ---- 内部 ----

    def _require_rspcli(self) -> str:
        if not executable_exists(self.rspcli_path):
            raise DriverError(
                "HHD 的 rspcli.exe 路径无效，请在客户端页面填写并保存路径",
                command=[self.rspcli_path] if self.rspcli_path else [],
                output=repr(self.rspcli_path),
            )
        return self.rspcli_path

    def _list_raw(self) -> str:
        rspcli = self._require_rspcli()
        command = [rspcli, "-list", "bridge"]
        exit_code, output = self._run(command)
        if exit_code != 0:
            raise DriverError(
                self._describe_list_failure(exit_code, output),
                command=command,
                exit_code=exit_code,
                output=output,
            )
        return output

    @staticmethod
    def _describe_list_failure(exit_code: int, output: str) -> str:
        if _looks_like_missing_elevation(output):
            return (
                "rspcli -list bridge 失败：rspcli 需要管理员权限才能运行。"
                "请以管理员身份启动本工具（或接受 UAC 提示后重试）。"
            )
        return f"rspcli -list bridge 失败（HRESULT {exit_code}）"

    def _elevated(self, rspcli: str, args: list[str], *, action: str) -> None:
        """提权执行一条会改系统的命令。非零退出码连同输出一起抛出。"""
        runner = self._run_elevated or run_elevated
        command = [rspcli, *args]
        exit_code, output = runner(command)
        if exit_code != 0:
            raise DriverError(
                f"{action}失败",
                command=command,
                exit_code=exit_code,
                output=output,
            )

    def _known_pairs(self) -> set[tuple[str, str]]:
        """当前端口对的快照，用来事后找出新建的那一对。

        列举失败时返回空集而不是抛异常：创建是主操作，观测失败不该
        让它看起来像没执行。
        """
        try:
            return {(port.com_name, port.peer or "") for port in self.list_ports()}
        except DriverError:
            return set()

    def _pair_is_gone(self, port: VirtualPort) -> bool:
        """复查列表，判断这一对是否已经不在了。

        两端都查：`-delete` 只给一个端口号，删掉之后对端也一起消失，
        所以任一端仍在列表里都算没删掉。名字全空时保守地返回 False。
        复查本身失败也返回 False——不能因为看不到就说删成功了。
        """
        names = {name for name in (port.com_name, port.peer) if name}
        if not names:
            return False
        try:
            ports = self.list_ports()
        except DriverError:
            return False
        present = {p.com_name for p in ports} | {p.peer for p in ports if p.peer}
        return not (names & present)

    def _locate_created(
        self, before: set[tuple[str, str]], com_number: int | None
    ) -> VirtualPort:
        """复查列表，找出刚建出来的那一对。

        列表复查失败或没发现新端口时都不算创建失败——驱动已经返回成功，
        只是事后观测不到。此时按请求的编号如实报告。
        """
        try:
            ports = self.list_ports()
        except DriverError:
            ports = []

        new_ports = [
            port
            for port in ports
            if (port.com_name, port.peer or "") not in before
        ]
        if new_ports:
            return new_ports[-1]

        if com_number is not None:
            return VirtualPort(
                com_name=f"COM{com_number}",
                backend_name=HhdBackend.name,
                peer=f"COM{com_number + 1}",
            )
        if ports:
            return ports[-1]
        return VirtualPort(com_name="", backend_name=HhdBackend.name)

    @staticmethod
    def _port_number(port: VirtualPort) -> str:
        """从端口对里取出 `-delete` 要的端口号。

        HHD 按端口号删除，`COM8` 与 `8` 都接受。端口名优先，没有数字时
        退到对端名；两者都没有就没法删，此时报错而不是猜一个号删掉别人
        的端口。
        """
        for name in (port.com_name, port.peer):
            if not name:
                continue
            match = _PORT_NUMBER.match(name.strip())
            if match is not None:
                return str(int(match.group(1)))
        raise DriverError(
            "该端口对没有可删除的端口号",
            command=[],
            output=f"com_name={port.com_name!r} peer={port.peer!r}",
        )

    @staticmethod
    def _parse_bridges(output: str) -> list[VirtualPort]:
        """把 `-list bridge` 的输出解析成端口对列表。

        认不出的行直接跳过——驱动会混入计数头与本地化提示语，不该让整次
        列举失败。空输出与「0 local bridges」都得到空列表。
        """
        ports: list[VirtualPort] = []
        for line in output.splitlines():
            match = _BRIDGE_LINE.match(line)
            if match is None:
                continue
            ports.append(
                VirtualPort(
                    com_name=match.group(1).upper(),
                    backend_name=HhdBackend.name,
                    peer=match.group(2).upper(),
                )
            )
        return ports


def _describe_attempt(
    kind: str, command: list[str], exit_code: int, output: str
) -> str:
    """把一次失败的尝试写成人能读的一行，保留驱动原样输出。"""
    detail = output.strip() or "(无输出)"
    return f"[{kind}] {' '.join(command[1:])} -> 退出码 {exit_code}: {detail}"
