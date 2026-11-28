"""HHD Software（Virtual Serial Port Tools）后端。

HHD 的命令行细节只出现在这个文件里。`rspcli.exe` 的 manifest 声明
`requireAdministrator`，非管理员连进程都起不来（Windows 直接报
`The requested operation requires elevation`），所以：

- **列举**走普通 runner——它需要捕获 stdout，而 `ShellExecuteExW` 那条
  提权路径不接管道。工具本身按 manifest 以管理员启动，正常运行下这条
  路径是通的；未提权时给出明确提示，不假装端口列表是空的。
- **创建 / 删除**走提权 runner，和 com0com 一致：失败时至少要能拿到
  真实退出码（HRESULT）。

`rspcli` 没有 `-status` 动词，只有 `-list`；端口对是否真的可用只能靠
`-list` 复查或枚举 `HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM`。

词汇注意：`rspcli` 自己的命令行动词是 `bridge`（外部命令串，必须原样
保留），但本工具里这个概念叫**虚拟串口对**（见 GLOSSARY）。
"""

from __future__ import annotations

import re

from remote_serial_tool.drivers.base import (
    DriverError,
    Runner,
    VirtualPort,
    VirtualPortBackend,
    delete_with_fallback,
    executable_exists,
    locate_created,
    run_subprocess,
)
from remote_serial_tool.drivers.elevation import run_elevated

# 一行端口对：`COM8 <-> COM9`。计数头、提示语、报错都不匹配，直接跳过。
_PAIR_LINE = re.compile(r"^\s*(COM\d+)\s*<->\s*(COM\d+)\s*$", re.IGNORECASE)

# 端口号：`COM8` 或裸 `8`。
_PORT_NUMBER = re.compile(r"^(?:COM)?(\d+)$", re.IGNORECASE)


def _number_of(name: str) -> str:
    """端口名的数字部分，`COM8` 与 `8` 都得到 `"8"`。认不出时返回原串。"""
    match = _PORT_NUMBER.match(str(name).strip())
    return str(int(match.group(1))) if match else str(name)


# 驱动对「这个端口号不存在」的几种说法。删端口对时另一端可能已经是孤儿，
# 对它发删除会拿到这类错误，按已删掉处理而不是报错。
_NOT_FOUND = re.compile(r"not found|does not exist|不存在|未找到", re.IGNORECASE)


def _is_not_found(output: str) -> bool:
    return bool(_NOT_FOUND.search(output or ""))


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

    HHD 的驱动后端是 UMDF 2 用户态驱动、有正规签名，不受 2026-04 撤销
    交叉签名信任的策略影响，因此在 Secure Boot 开启、不按 F7 的机器上
    也能工作，`is_secure_boot_safe()` 恒为 True。
    """

    name = "hhd"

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
        return self._parse_pairs(self._list_raw())

    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建一对虚拟串口。

        com_number 给定时申请 `--bridge-ports n,n+1`；为 None 时省掉这个
        参数，由驱动自行分配。成功后复查 `-list` 拿到驱动实际给的名字。
        """
        rspcli = self._require_rspcli()
        before = self._snapshot()

        args = ["-create", "bridge"]
        if com_number is not None:
            args += ["--bridge-ports", f"{com_number},{com_number + 1}"]
        self._elevated(rspcli, args, action="创建虚拟串口对")

        try:
            ports = self.list_ports()
        except DriverError:
            ports = []
        return locate_created(ports, before, com_number, HhdBackend.name)

    def delete(self, port: VirtualPort) -> None:
        """删除整个虚拟串口对。

        实测（HHD VSPT 7.35，2026-11-28）：`rspcli -delete N` 只删掉端口 N
        自己，bridge 的另一端会变成孤儿设备——`-list bridge` 里已经没有它，
        但 PnP 节点与 SERIALCOMM 都还在，用户看到的就是「没成对删除」。

        所以**两端都无条件发一次** `-delete`，不先查 `-list` 判断在不在：
        孤儿端口恰恰查不到，跳过它就会永久残留。驱动对不存在的端口号会返回
        一个明确的「not found」错误，那种情况按已删掉处理。

        每一端删完复查该端口号是否消失；复查本身失败时不声称成功。
        """
        rspcli = self._require_rspcli()
        run_elevated_fn = self._run_elevated or run_elevated

        for number in self._pair_numbers(port):
            attempts: list[str] = []
            try:
                delete_with_fallback(
                    port,
                    [[rspcli, "-delete", number]],
                    run=self._run,
                    run_elevated=run_elevated_fn,
                    pair_is_gone=lambda n=number: self._port_is_gone(n),
                    attempts=attempts,
                )
            except DriverError as exc:
                if not _is_not_found(exc.output):
                    raise
                # 该端口号本来就不存在，视为已删除

    @staticmethod
    def _pair_numbers(port: VirtualPort) -> list[str]:
        """端口对两端的端口号，去重且保持顺序。"""
        numbers: list[str] = []
        for name in (port.com_name, port.peer):
            if not name:
                continue
            match = _PORT_NUMBER.match(str(name).strip())
            if match is None:
                continue
            number = str(int(match.group(1)))
            if number not in numbers:
                numbers.append(number)
        if not numbers:
            HhdBackend._port_number(port)  # 复用它的报错
        return numbers

    def _port_is_gone(self, number: str) -> bool:
        """复查该端口号是否已不在桥接列表里。

        孤儿端口不在 `-list bridge` 里，所以这里只能判断「桥接配置里没有
        它了」；PnP 节点是否清理由驱动负责。
        """
        try:
            ports = self.list_ports()
        except DriverError:
            return False
        present = {_number_of(name) for item in ports for name in item.names}
        return number not in present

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

    def _snapshot(self) -> set[tuple[str, str]]:
        """当前端口对的快照，用来事后找出新建的那一对。

        列举失败时返回空集而不是抛异常：创建是主操作，观测失败不该
        让它看起来像没执行。
        """
        try:
            return {(port.com_name, port.peer) for port in self.list_ports()}
        except DriverError:
            return set()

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
            "该虚拟串口对没有可删除的端口号",
            command=[],
            output=f"com_name={port.com_name!r} peer={port.peer!r}",
        )

    @staticmethod
    def _parse_pairs(output: str) -> list[VirtualPort]:
        """把 `-list bridge` 的输出解析成虚拟串口对列表。

        认不出的行直接跳过——驱动会混入计数头与本地化提示语，不该让整次
        列举失败。空输出与「0 local bridges」都得到空列表。
        """
        ports: list[VirtualPort] = []
        for line in output.splitlines():
            match = _PAIR_LINE.match(line)
            if match is None:
                continue
            ports.append(
                VirtualPort(
                    com_name=match.group(1).upper(),
                    peer=match.group(2).upper(),
                    backend_name=HhdBackend.name,
                )
            )
        return ports
