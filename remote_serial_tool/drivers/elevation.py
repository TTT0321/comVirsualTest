"""提权执行：ShellExecuteExW(runas) + WaitForSingleObject。

com0com 的 install/remove 需要管理员权限，普通 `subprocess.run` 会失败。
这里以 `runas` 动词启动进程，再同步等待它结束并取真实退出码。

非 Windows 平台回退到普通 subprocess——开发调试时用得上，也让这个
模块在 Linux CI 上可导入。
"""

from __future__ import annotations

import os
import subprocess
import sys

from remote_serial_tool.drivers.base import decode_console, run_subprocess

# 必须拿到进程句柄才能等待；否则 ShellExecuteExW 只返回是否启动成功
SEE_MASK_NOCLOSEPROCESS = 0x00000040
# 不弹控制台窗口
SEE_MASK_NO_CONSOLE = 0x00008000
SW_HIDE = 0

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INFINITE = 0xFFFFFFFF

# 提权进程最长等 2 分钟。UAC 提示可能停很久，但不该无限等下去。
DEFAULT_TIMEOUT_MS = 120_000


def _shell_execute_ex_w():
    """构造 _SHELLEXECUTEINFOW 的字段表。

    字段顺序必须与 Windows SDK 一致——顺序错了 ShellExecuteExW 会读到
    垃圾指针。只在真正调用时才定义，避免在非 Windows 上 import ctypes 结构。
    """
    import ctypes
    from ctypes import wintypes

    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    return _SHELLEXECUTEINFOW


def _quote(argument: str) -> str:
    """按 Windows 命令行规则给参数加引号。

    lpParameters 是一整条字符串，驱动重新解析，所以带空格的参数必须引起来。
    """
    if not argument or any(character in argument for character in ' \t"'):
        escaped = argument.replace('"', r"\"")
        return f'"{escaped}"'
    return argument


def _already_elevated() -> bool:
    """当前进程是否已经具备管理员权限。

    重复实现而不复用 `remote_serial_tool.admin.is_admin`：drivers 层不该
    依赖上层模块，而这里只需要一个布尔判断。
    """
    if sys.platform != "win32":
        return False
    import ctypes

    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run_elevated(
    command: list[str],
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> tuple[int, str]:
    """以管理员权限运行一条命令，同步等待并返回 (退出码, 输出)。

    已经提权时直接走 `run_subprocess`（带 `CREATE_NO_WINDOW`），既不弹
    UAC 也不闪黑框——打包版通过 manifest 一启动就是管理员，走的就是这条
    路。未提权时才用 `ShellExecuteEx(runas)`，那一步 Windows 必然为新进程
    分配控制台，黑框无法避免（`SW_HIDE` 只管主窗口，管不到控制台）。

    非 Windows 回退到 subprocess.run。用户取消 UAC 时返回 (-1, 说明)。
    提权进程的输出拿不到（ShellExecuteEx 不接管道），所以输出位置会写明
    这一点，避免把「无输出」误读成「无错误」。
    """
    if sys.platform != "win32":
        return _run_fallback(command)

    # 空命令与路径校验必须在任何分支之前。已提权时下面会直接走
    # run_subprocess，它拿到空 argv 会抛 IndexError、拿到不存在的路径会抛
    # FileNotFoundError——校验放到提权分支后面，这两条路就漏了，而且报错
    # 会随当前进程是否管理员而变化。校验前置后两条路给出同一条中文说明。
    if not command:
        return -1, "提权执行失败：命令为空"

    executable = command[0]
    if not os.path.isfile(executable):
        return -1, f"提权执行失败：可执行文件不存在 {executable!r}"

    if _already_elevated():
        return run_subprocess(command, timeout=timeout_ms / 1000)

    import ctypes
    from ctypes import wintypes

    _SHELLEXECUTEINFOW = _shell_execute_ex_w()

    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NO_CONSOLE
    sei.lpVerb = "runas"
    sei.lpFile = executable
    sei.lpParameters = " ".join(_quote(argument) for argument in command[1:])
    sei.lpDirectory = os.path.dirname(executable) or None
    sei.nShow = SW_HIDE

    started = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
    if not started:
        error = ctypes.windll.kernel32.GetLastError()
        return -1, (f"提权启动失败 (error={error})：可能取消了 UAC 提示，或可执行文件路径无效")

    handle = sei.hProcess
    try:
        waited = ctypes.windll.kernel32.WaitForSingleObject(handle, timeout_ms)
        if waited == WAIT_TIMEOUT:
            return -1, f"提权执行超时（{timeout_ms // 1000} 秒）"
        exit_code = wintypes.DWORD()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        return int(exit_code.value), _NO_OUTPUT_NOTE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _run_fallback(command: list[str]) -> tuple[int, str]:
    """非 Windows 的降级路径：普通子进程，输出按控制台编码解。"""
    try:
        completed = subprocess.run(command, capture_output=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    return completed.returncode, decode_console(
        (completed.stdout or b"") + (completed.stderr or b"")
    )


_NO_OUTPUT_NOTE = "（提权进程的输出不经管道，无法捕获；失败时请查看驱动自己的日志）"
