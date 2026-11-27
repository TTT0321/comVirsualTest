"""管理员权限检查（spec:82「`__main__.py` 入口，含管理员权限检查」）。

两个驱动后端都需要提权：com0com 的 `install`/`remove`，HHD 的
`rspcli.exe`（非管理员直接报 WinError 740）。打包后的 exe 由 manifest
的 `requireAdministrator` 保证提权，但从源码运行时（`python -m
remote_serial_tool`）没有任何东西会替我们提权。

因此这里做一次**不阻断**的检查：没提权时给出清楚的警告，说明哪些功能
会不可用，然后照常启动。工具在没有驱动后端时仍然可用——可以旁观流量、
可以当服务端跑物理串口——所以硬拦住用户是错的。

判断函数可注入，因此「未提权时会不会警告」不需要真的降权就能测。
"""

from __future__ import annotations

import ctypes
import sys
from typing import Callable

# 管理员组在 access token 里的 SID
_ADMIN_SID = "S-1-5-32-544"

WARNING_TITLE = "未以管理员身份运行"

WARNING_MESSAGE = (
    "本工具没有管理员权限，虚拟串口对相关功能将不可用：\n"
    "  · 创建 / 删除虚拟串口对会失败（驱动后端需要提权）\n"
    "  · HHD 的 rspcli.exe 会报 WinError 740\n\n"
    "旁观流量、服务端的物理串口与 TCP 监听都不受影响。\n"
    "如需管理虚拟串口对，请关闭本窗口，右键程序选择「以管理员身份运行」。"
)


def is_admin() -> bool:
    """当前进程是否以管理员权限运行。

    非 Windows 一律返回 False：驱动后端只在 Windows 上存在，而这里
    的答案只用来决定要不要警告。
    """
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        # 取不到就当作没提权：宁可多警告一次，也不要假装有权限
        return False


def admin_warning(is_admin_predicate: Callable[[], bool] | None = None) -> str:
    """需要警告时返回警告正文，已提权时返回空串。

    `is_admin_predicate` 是注入点：测试用一个返回 False 的假函数就能
    验证警告文案，不必真的降权运行。
    """
    predicate = is_admin_predicate if is_admin_predicate is not None else is_admin
    if predicate():
        return ""
    return WARNING_MESSAGE
