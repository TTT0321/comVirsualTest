"""com0com 后端。

com0com 的命令行细节只出现在这个文件里。`setupc list` 不需要提权，
`install` / `remove` 需要——提权路径由可注入的 elevated runner 承担，
所以命令构造与输出解析都能用假 runner 测。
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

# 驱动设备名形如 CNCA0 / CNCB12，后面跟零个或多个 Key=Value 选项
_DEVICE_LINE = re.compile(r"^(CNC[AB])(\d+)$", re.IGNORECASE)


class Com0comBackend(VirtualPortBackend):
    """com0com（`setupc.exe`）实现。

    注意：com0com 是未签名的内核态驱动，在 Secure Boot 开启且不按 F7
    的交付环境里不可用，因此 `is_secure_boot_safe()` 恒为 False。
    """

    name = "com0com"

    def __init__(
        self,
        setupc_path: str = "",
        *,
        runner: Runner | None = None,
        elevated_runner: Runner | None = None,
    ) -> None:
        self.setupc_path = setupc_path
        self._run = runner or run_subprocess
        self._run_elevated = elevated_runner

    # ---- 接口实现 ----

    def probe(self) -> bool:
        """setupc.exe 存在即视为已安装。不执行任何命令。"""
        return executable_exists(self.setupc_path)

    def list_ports(self) -> list[VirtualPort]:
        """解析 `setupc list`，把 CNCA<n> 与 CNCB<n> 配成一对。"""
        output = self._list_raw()
        return self._pair_ports(self._parse_devices(output))

    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建一对虚拟串口。

        com_number 给定时申请 COM<n> ↔ COM<n+1>；为 None 时只发
        `install`，由驱动自行分配。成功后复查 `list` 拿到驱动实际给的
        端口名——驱动可能拒绝指定编号而另选，以它说的为准。
        """
        setupc = self._require_setupc()
        before = self._snapshot()

        args = ["install"]
        if com_number is not None:
            args += [f"PortName=COM{com_number}", f"PortName=COM{com_number + 1}"]
        self._elevated(setupc, args, action="创建虚拟串口对")

        try:
            ports = self.list_ports()
        except DriverError:
            ports = []
        return locate_created(ports, before, com_number, Com0comBackend.name)

    def delete(self, port: VirtualPort) -> None:
        """删除虚拟串口对，按三语法兜底。

        1. 非提权诊断运行，直接拿到驱动真实报错（语法错误 / 占用 / 权限）
        2. 逐个提权重试——每步都可能弹 UAC
        3. 全部失败后复查 `list`，端口对已消失也视为成功

        失败时抛 DriverError，消息里汇总每一次尝试与驱动原样输出。
        """
        setupc = self._require_setupc()
        targets = self._delete_targets(port)
        attempts: list[str] = []

        delete_with_fallback(
            port,
            [[setupc, "remove", target] for target in targets],
            run=self._run,
            run_elevated=self._run_elevated or run_elevated,
            pair_is_gone=lambda: self._pair_is_gone(port),
            attempts=attempts,
        )

    def is_secure_boot_safe(self) -> bool:
        return False

    # ---- 内部 ----

    def _require_setupc(self) -> str:
        if not executable_exists(self.setupc_path):
            raise DriverError(
                "com0com 的 setupc.exe 路径无效，请在客户端页面填写并保存路径",
                command=[self.setupc_path] if self.setupc_path else [],
                output=repr(self.setupc_path),
            )
        return self.setupc_path

    def _list_raw(self) -> str:
        setupc = self._require_setupc()
        command = [setupc, "list"]
        exit_code, output = self._run(command)
        if exit_code != 0:
            raise DriverError(
                "setupc list 失败",
                command=command,
                exit_code=exit_code,
                output=output,
            )
        return output

    def _elevated(self, setupc: str, args: list[str], *, action: str) -> None:
        """提权执行一条会改系统的命令。非零退出码连同驱动原样输出一起抛出。"""
        runner = self._run_elevated or run_elevated
        command = [setupc, *args]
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
    def _delete_targets(port: VirtualPort) -> list[str]:
        """按兜底顺序给出 `remove` 的参数：端口名 → CNCAx → CNCBx。"""
        targets: list[str] = []
        if port.com_name:
            targets.append(f"PortName={port.com_name}")
        targets.extend(port.device_ids)
        if not targets:
            raise DriverError(
                "该虚拟串口对没有可删除的端口名或驱动设备名",
                command=[],
                output=f"com_name={port.com_name!r} device_ids={port.device_ids!r}",
            )
        return targets

    def _pair_is_gone(self, port: VirtualPort) -> bool:
        """复查列表，判断这一对是否已经不在了。

        复查本身失败时保守地返回 False——不能因为看不到就把失败说成成功。
        """
        try:
            output = self._list_raw()
        except DriverError:
            return False

        devices = self._parse_devices(output)
        if port.device_ids:
            return not any(device in devices for device in port.device_ids)
        if port.com_name:
            return port.com_name not in devices.values()
        return False

    @staticmethod
    def _parse_devices(output: str) -> dict[str, str | None]:
        """把输出解析成 {驱动设备名大写: COM 名或 None}。

        无法识别的行直接跳过——驱动的输出里混进提示文字时不该让整次
        列举失败。`PortName=-` 与空值都表示未分配。
        """
        devices: dict[str, str | None] = {}
        for line in output.splitlines():
            parts = line.split()
            if not parts:
                continue
            match = _DEVICE_LINE.match(parts[0])
            if match is None:
                continue
            device = parts[0].upper()
            name: str | None = None
            for part in parts[1:]:
                key, _, value = part.partition("=")
                if key.lower() == "portname":
                    name = value if value and value != "-" else None
            devices[device] = name
        return devices

    @staticmethod
    def _pair_ports(devices: dict[str, str | None]) -> list[VirtualPort]:
        """按后缀数字把 CNCA<n> 与 CNCB<n> 配成一对。

        只保留至少一端有 COM 名的对；两端都未分配的对用户没有意义。
        一端未分配时 peer 是空串而不是 None——单口形态在 ADR-0002 里
        已被否决，抽象层不表示它。
        """
        ports: list[VirtualPort] = []
        for device in sorted(devices):
            if not device.startswith("CNCA"):
                continue
            peer_device = "CNCB" + device[4:]
            if peer_device not in devices:
                continue
            com_name = devices[device]
            peer = devices[peer_device]
            if com_name is None and peer is None:
                continue
            # 只有对端有名字时，把它当作工具面向用户的端口名，对端留空。
            if com_name is None:
                com_name, peer = peer, None
            ports.append(
                VirtualPort(
                    com_name=com_name or "",
                    peer=peer or "",
                    backend_name=Com0comBackend.name,
                    device_ids=(device, peer_device),
                )
            )
        return ports
