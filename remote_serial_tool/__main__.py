"""程序入口。

后续票会在这里加上管理员权限检查（驱动后端需要提权）。
"""

from remote_serial_tool.app import run

if __name__ == "__main__":
    raise SystemExit(run())
