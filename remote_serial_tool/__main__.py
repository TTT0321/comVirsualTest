"""程序入口。

驱动后端需要提权，而打包后的 exe 靠 manifest 拿到管理员权限；从源码
运行时没人替我们提权，所以这里主动检查一次并给出警告（不阻断）。
"""

from __future__ import annotations

import sys

from remote_serial_tool.admin import admin_warning
from remote_serial_tool.app import run


def main(argv: list[str] | None = None, *, is_admin_predicate=None) -> int:
    """启动工具。未提权时先打印警告，再照常进入界面。

    警告走 stderr 而不是弹窗：从源码运行时用户就在终端里，而且启动早期
    弹模态框会挡住界面出来。打包后的 exe 已由 manifest 提权，不会走到
    这条分支。
    """
    warning = admin_warning(is_admin_predicate)
    if warning:
        print(f"[警告] {warning}", file=sys.stderr)
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
