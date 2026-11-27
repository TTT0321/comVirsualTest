"""探测已安装的驱动后端。

只做「装没装、路径在哪」的判断，不创建端口。UI 用它决定默认选哪个
后端、哪些后端不可用，以及后端路径输入框里预填什么（spec 用户故事 8）。

HHD 是交付后端（用户态驱动，免 F7），com0com 只是开发期兜底，所以
候选顺序与 `available_backends()` 的返回顺序都把 HHD 排在前面。
"""

from __future__ import annotations

import os

from remote_serial_tool.drivers.base import VirtualPortBackend, executable_exists
from remote_serial_tool.drivers.com0com import Com0comBackend
from remote_serial_tool.drivers.hhd import HhdBackend

# com0com 安装器常见的落点。优先 x64，再 32 位兼容目录。
COM0COM_CANDIDATES = (
    r"C:\Program Files (x86)\com0com\setupc.exe",
    r"C:\Program Files\com0com\setupc.exe",
)

SETUPC_ENV_VAR = "COM0COM_SETUPC"

# HHD 安装器的固定落点，外加几个可能的重定向/兼容目录。真实的
# %ProgramFiles% 在运行时展开，见 hhd_candidates()。
HHD_RELATIVE_PATH = r"HHD Software\Virtual Serial Port Tools\rspcli.exe"

# 静态候选：装机时被装到非默认盘符或自定义目录的情形只能靠显式配置
# 或环境变量兜住，这里放最常见的两处。
HHD_CANDIDATES = (
    r"C:\Program Files\HHD Software\Virtual Serial Port Tools\rspcli.exe",
    r"C:\Program Files (x86)\HHD Software\Virtual Serial Port Tools\rspcli.exe",
)

# 用来展开 `%ProgramFiles%` 的环境变量，按优先级排列。测试会把它清空，
# 免得本机真装了 HHD 就污染「没装」的断言。
PROGRAM_FILES_ENV_VARS = ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")

RSPCLI_ENV_VAR = "HHD_RSPCLI"

# 支持的后端名，按优先级排列。UI 的下拉框也照这个顺序。
BACKEND_NAMES = ("hhd", "com0com")


def hhd_candidates() -> tuple[str, ...]:
    """HHD 的候选路径：先按运行时环境变量展开，再退到静态候选。

    `%ProgramFiles%` 在中文/重定向系统上不一定是 `C:\\Program Files`，
    所以优先用环境变量拼。32 位安装器可能落在 `ProgramFiles(x86)`。
    """
    candidates: list[str] = []
    for env_var in PROGRAM_FILES_ENV_VARS:
        root = os.environ.get(env_var, "")
        if root:
            candidates.append(os.path.join(root, HHD_RELATIVE_PATH))
    candidates.extend(HHD_CANDIDATES)
    # 去重但保持顺序
    seen: set[str] = set()
    ordered: list[str] = []
    for candidate in candidates:
        key = os.path.normcase(candidate)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(candidate)
    return tuple(ordered)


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


def find_rspcli(explicit: str = "") -> str:
    """找出 rspcli.exe 的位置。显式配置优先，其次环境变量，最后猜常见路径。"""
    if executable_exists(explicit):
        return explicit

    from_env = os.environ.get(RSPCLI_ENV_VAR, "")
    if executable_exists(from_env):
        return from_env

    for candidate in hhd_candidates():
        if executable_exists(candidate):
            return candidate

    return ""


def find_backend_path(name: str, explicit: str = "") -> str:
    """按后端名找它的可执行文件。未知名字返回空串。"""
    if name == HhdBackend.name:
        return find_rspcli(explicit)
    if name == Com0comBackend.name:
        return find_setupc(explicit)
    return ""


def make_backend(
    name: str,
    backend_path: str = "",
    *,
    runner=None,
    elevated_runner=None,
) -> VirtualPortBackend:
    """按名字构造后端。

    显式给的路径无效时回落到自动探测——用户换了安装目录不必先清空
    配置里的旧路径。未知名字抛 ValueError，让配置错误立刻暴露而不是
    悄悄回落到别的后端。
    """
    if name == HhdBackend.name:
        return HhdBackend(
            find_rspcli(backend_path),
            runner=runner,
            elevated_runner=elevated_runner,
        )
    if name == Com0comBackend.name:
        return Com0comBackend(
            find_setupc(backend_path),
            runner=runner,
            elevated_runner=elevated_runner,
        )
    raise ValueError(f"未知的驱动后端: {name!r}")


def available_backends() -> list[VirtualPortBackend]:
    """本机实际可用的后端，HHD 优先。探测不执行驱动命令，所以很便宜。"""
    backends: list[VirtualPortBackend] = []
    hhd = HhdBackend(find_rspcli())
    if hhd.probe():
        backends.append(hhd)
    com0com = Com0comBackend(find_setupc())
    if com0com.probe():
        backends.append(com0com)
    return backends


def installed_backend_names() -> set[str]:
    """本机已安装的后端名集合。UI 用它把不可用的后端标出来。"""
    return {backend.name for backend in available_backends()}


def default_backend_name() -> str:
    """默认选哪个后端：装了就选 HHD，否则看还装了什么，都没有就选 HHD。"""
    for backend in available_backends():
        return backend.name
    return HhdBackend.name


def describe_install_hint(name: str = HhdBackend.name) -> str:
    """后端不可用时给用户看的一句话提示。"""
    if name == Com0comBackend.name:
        return (
            "未找到 com0com 的 setupc.exe。请安装 com0com，"
            f"或把 {SETUPC_ENV_VAR} 环境变量指到 setupc.exe。"
        )
    return (
        "未找到 HHD Virtual Serial Port Tools 的 rspcli.exe。"
        r"请安装 HHD Virtual Serial Port Tools（默认落在 "
        r"%ProgramFiles%\HHD Software\Virtual Serial Port Tools\），"
        f"或把 {RSPCLI_ENV_VAR} 环境变量指到 rspcli.exe。"
    )
