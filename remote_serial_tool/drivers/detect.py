"""探测已安装的驱动后端。

只做「装没装、路径在哪」的判断，不创建端口。UI 用它决定默认选哪个
后端，以及驱动路径输入框里预填什么。
"""

from __future__ import annotations

import os

from remote_serial_tool.drivers.base import VirtualPortBackend, executable_exists
from remote_serial_tool.drivers.com0com import Com0comBackend

# com0com 安装器常见的落点。优先 x64，再 32 位兼容目录。
COM0COM_CANDIDATES = (
    r"C:\Program Files (x86)\com0com\setupc.exe",
    r"C:\Program Files\com0com\setupc.exe",
)

SETUPC_ENV_VAR = "COM0COM_SETUPC"


def find_setupc(explicit: str = "") -> str:
    """找出 setupc.exe 的位置。显式配置优先，其次环境变量，最后猜常见路径。"""
    if executable_exists(explicit):
        return explicit

    from_env = os.environ.get(SETUPC_ENV_VAR, "")
    if executable_exists(from_env):
        return from_env

    for candidate in COM0COM_CANDIDATES:
        if executable_exists(candidate):
            return candidate

    return ""


def make_backend(
    name: str,
    driver_path: str = "",
    *,
    runner=None,
    elevated_runner=None,
) -> VirtualPortBackend:
    """按名字构造后端。

    目前只有 com0com 有实现（HHD 是后续票）。未知名字抛 ValueError，
    让配置错误立刻暴露而不是悄悄回落到别的驱动。
    """
    if name == Com0comBackend.name:
        return Com0comBackend(
            find_setupc(driver_path),
            runner=runner,
            elevated_runner=elevated_runner,
        )
    raise ValueError(f"未知的驱动后端: {name!r}")


def available_backends() -> list[VirtualPortBackend]:
    """本机实际可用的后端。探测不执行驱动命令，所以很便宜。"""
    backend = Com0comBackend(find_setupc())
    return [backend] if backend.probe() else []


def describe_install_hint() -> str:
    """没装 com0com 时给用户看的一句话提示。"""
    return (
        "未找到 com0com 的 setupc.exe。请安装 com0com，"
        f"或把 {SETUPC_ENV_VAR} 环境变量指到 setupc.exe。"
    )
