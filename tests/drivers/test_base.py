"""VirtualPortBackend 抽象与 VirtualPort 数据类的契约。"""

from __future__ import annotations

import subprocess

import pytest

from remote_serial_tool.drivers import base
from remote_serial_tool.drivers.base import (
    DriverError,
    VirtualPort,
    VirtualPortBackend,
    decode_console,
)


def test_virtual_port_is_value_data():
    port = VirtualPort(
        com_name="COM5",
        peer="COM6",
        backend_name="com0com",
        device_ids=("CNCA0", "CNCB0"),
    )

    assert port.com_name == "COM5"
    assert port.peer == "COM6"
    assert port.backend_name == "com0com"
    assert port.device_ids == ("CNCA0", "CNCB0")
    assert port == VirtualPort(
        com_name="COM5",
        peer="COM6",
        backend_name="com0com",
        device_ids=("CNCA0", "CNCB0"),
    )


def test_virtual_port_is_immutable():
    port = VirtualPort(com_name="COM5", peer="COM6", backend_name="com0com")

    with pytest.raises(AttributeError):
        port.com_name = "COM9"  # type: ignore[misc]


def test_virtual_port_always_has_a_peer():
    """ADR-0002 只采纳成对端口，抽象层不该能表示单口接管道。"""
    port = VirtualPort(com_name="COM5", peer="COM6", backend_name="com0com")

    assert port.peer == "COM6"
    assert port.device_ids == ()
    assert port.names == ("COM5", "COM6")


def test_virtual_port_rejects_a_missing_peer():
    with pytest.raises(TypeError):
        VirtualPort(com_name="COM5", backend_name="com0com")  # type: ignore[call-arg]


def test_backend_cannot_be_instantiated_directly():
    with pytest.raises(TypeError):
        VirtualPortBackend()  # type: ignore[abstract]


def test_backend_requires_every_operation():
    class Incomplete(VirtualPortBackend):
        name = "incomplete"

        def probe(self) -> bool:
            return True

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def test_driver_error_carries_the_raw_driver_output():
    error = DriverError(
        "创建失败",
        command=[r"C:\com0com\setupc.exe", "install", "PortName=COM5"],
        exit_code=5,
        output="拒绝访问。",
    )

    assert error.exit_code == 5
    assert error.output == "拒绝访问。"
    assert error.command[-1] == "PortName=COM5"
    assert "创建失败" in str(error)
    assert "拒绝访问。" in str(error)


# ---- 控制台解码 ----


def test_decode_console_uses_the_oem_code_page():
    assert decode_console("拒绝访问。".encode("gbk")) == "拒绝访问。"


def test_decode_console_replaces_illegal_bytes_instead_of_raising():
    assert isinstance(decode_console(b"\xff\xfe bad"), str)


def test_run_subprocess_accepts_a_custom_decoder(monkeypatch):
    """不同驱动的输出编码不同，解码策略必须是可替换的。"""
    completed = subprocess.CompletedProcess([], 0, stdout=b"ok", stderr=b"")
    monkeypatch.setattr(base.subprocess, "run", lambda *a, **k: completed)
    seen: list[bytes] = []

    def decoder(raw: bytes) -> str:
        seen.append(raw)
        return "decoded"

    exit_code, output = base.run_subprocess(["tool"], decoder=decoder)

    assert (exit_code, output) == (0, "decoded")
    assert seen == [b"ok"]


def test_run_subprocess_reports_a_launch_failure_instead_of_raising(monkeypatch):
    def fake_run(*args, **kwargs):
        raise OSError("找不到文件")

    monkeypatch.setattr(base.subprocess, "run", fake_run)

    exit_code, output = base.run_subprocess(["tool"])

    assert exit_code != 0
    assert "找不到文件" in output


def test_run_subprocess_runs_in_the_executable_directory(monkeypatch, tmp_path):
    """com0com 的 setupc.exe 靠当前工作目录找同目录的 setup.dll。

    从别处调用会静默失败（退出码 1、无输出），所以子进程的工作目录必须
    切到可执行文件自己所在的目录。
    """
    executable = tmp_path / "setupc.exe"
    executable.write_bytes(b"")
    seen: dict[str, object] = {}
    completed = subprocess.CompletedProcess([], 0, stdout=b"ok", stderr=b"")

    def fake_run(command, **kwargs):
        seen["cwd"] = kwargs.get("cwd")
        return completed

    monkeypatch.setattr(base.subprocess, "run", fake_run)

    base.run_subprocess([str(executable), "list"])

    assert seen["cwd"] == str(tmp_path)


def test_run_subprocess_leaves_cwd_alone_when_the_path_has_no_directory(monkeypatch):
    """裸命令名（靠 PATH 解析）没有可用的目录，不该硬塞一个 cwd。"""
    seen: dict[str, object] = {}
    completed = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

    def fake_run(command, **kwargs):
        seen["cwd"] = kwargs.get("cwd")
        return completed

    monkeypatch.setattr(base.subprocess, "run", fake_run)

    base.run_subprocess(["tool"])

    assert seen["cwd"] is None
