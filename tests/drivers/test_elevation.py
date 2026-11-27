"""提权执行：非 Windows 上必须优雅降级，参数引号必须正确。"""

from __future__ import annotations

import subprocess
import sys

import pytest

from remote_serial_tool.drivers import elevation


def test_non_windows_falls_back_to_a_plain_subprocess(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 7, stdout="输出".encode("gbk"), stderr=b"")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(elevation.subprocess, "run", fake_run)

    exit_code, output = elevation.run_elevated(["tool", "install"])

    assert calls == [["tool", "install"]]
    assert exit_code == 7
    assert output == "输出"


def test_non_windows_merges_stdout_and_stderr(monkeypatch):
    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 1, stdout="前半".encode("gbk"), stderr="后半".encode("gbk")
        )

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(elevation.subprocess, "run", fake_run)

    _, output = elevation.run_elevated(["tool"])

    assert output == "前半后半"


def test_non_windows_reports_a_launch_failure_instead_of_raising(monkeypatch):
    def fake_run(command, **kwargs):
        raise OSError("找不到文件")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(elevation.subprocess, "run", fake_run)

    exit_code, output = elevation.run_elevated(["tool"])

    assert exit_code != 0
    assert "找不到文件" in output


def test_empty_command_is_rejected():
    assert elevation.run_elevated([])[0] != 0


def test_missing_executable_is_reported_before_launching(tmp_path):
    exit_code, output = elevation.run_elevated([str(tmp_path / "nope.exe"), "install"])

    assert exit_code != 0
    assert "不存在" in output


@pytest.mark.skipif(sys.platform != "win32", reason="引号规则只在 Windows 生效")
def test_windows_quotes_arguments_containing_spaces():
    assert elevation._quote("PortName=COM5") == "PortName=COM5"
    assert elevation._quote(r"C:\Program Files\x") == r'"C:\Program Files\x"'


def test_quote_leaves_plain_arguments_alone():
    assert elevation._quote("install") == "install"
