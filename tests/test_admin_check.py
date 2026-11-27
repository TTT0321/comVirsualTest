"""管理员权限检查（spec:82）：未提权时警告，但绝不阻断启动。"""

from __future__ import annotations

import remote_serial_tool.__main__ as entry
from remote_serial_tool import admin


def test_the_warning_explains_what_stops_working():
    warning = admin.admin_warning(lambda: False)

    assert admin.WARNING_TITLE in warning or "管理员" in warning
    assert "虚拟串口对" in warning
    assert "WinError 740" in warning


def test_the_warning_names_what_still_works():
    """不阻断就得说清楚还能干什么，否则用户会以为整个工具不能用了。"""
    warning = admin.admin_warning(lambda: False)

    assert "旁观" in warning
    assert "不受影响" in warning


def test_an_elevated_process_gets_no_warning():
    assert admin.admin_warning(lambda: True) == ""


def test_the_predicate_is_the_injection_point():
    """判断函数可注入，所以「未提权会不会警告」不必真的降权就能测。"""
    calls: list[int] = []

    def predicate() -> bool:
        calls.append(1)
        return False

    admin.admin_warning(predicate)

    assert calls == [1]


def test_no_warning_by_default_on_this_platform():
    """默认谓词走真实实现；这里只验证它可调用且返回布尔。"""
    assert isinstance(admin.is_admin(), bool)


# ---- 入口：警告不阻断 ----


def test_the_entry_point_still_starts_the_gui_when_not_elevated(monkeypatch, capsys):
    started: list[object] = []
    monkeypatch.setattr(entry, "run", lambda argv=None: started.append(argv) or 0)

    code = entry.main([], is_admin_predicate=lambda: False)

    assert code == 0
    assert started == [[]], "未提权也必须照常启动"
    assert "管理员" in capsys.readouterr().err


def test_the_entry_point_is_silent_when_elevated(monkeypatch, capsys):
    started: list[object] = []
    monkeypatch.setattr(entry, "run", lambda argv=None: started.append(argv) or 0)

    entry.main([], is_admin_predicate=lambda: True)

    assert started, "已提权时也要启动"
    assert capsys.readouterr().err == ""


# ---- 提权重启的命令行 ----


def test_relaunch_uses_the_module_form_when_running_from_source(monkeypatch):
    """源码运行时 sys.executable 是 python，直接重启会得到一个空解释器。

    必须带上 `-m remote_serial_tool`，否则重启出来的窗口里没有程序。
    """
    monkeypatch.setattr(admin.sys, "frozen", False, raising=False)
    monkeypatch.setattr(admin.sys, "executable", r"C:\Python\python.exe")

    command = admin.relaunch_command(["main.py", "--flag"])

    assert command == [r"C:\Python\python.exe", "-m", "remote_serial_tool", "--flag"]


def test_relaunch_uses_the_exe_directly_when_frozen(monkeypatch):
    """打包后 argv[0] 就是 exe，重启自己即可，不需要 -m。"""
    monkeypatch.setattr(admin.sys, "frozen", True, raising=False)
    monkeypatch.setattr(admin.sys, "executable", r"C:\App\tool.exe")

    command = admin.relaunch_command([r"C:\App\tool.exe"])

    assert command == [r"C:\App\tool.exe"]
    assert "-m" not in command
