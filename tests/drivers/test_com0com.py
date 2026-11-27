"""com0com 后端：探测安装、解析 `setupc list`、构造创建命令。

全部经由假 runner，不碰真机。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers.base import DriverError
from remote_serial_tool.drivers.com0com import Com0comBackend
from tests.fakes import FakeRunner

SETUPC = r"C:\Program Files (x86)\com0com\setupc.exe"

# 实测过的真实格式：设备名 + PortName=，未分配的端口写 `-`
REAL_LIST_OUTPUT = (
    "CNCA0 PortName=COM5 EmuBR=yes\n"
    "CNCB0 PortName=COM6 EmuBR=yes\n"
    "CNCA1 PortName=COM7 EmuBR=yes\n"
    "CNCB1 PortName=COM8 EmuBR=yes\n"
)


def make_backend(runner: FakeRunner, path: str = SETUPC) -> Com0comBackend:
    return Com0comBackend(path, runner=runner)


# ---- probe ----


def test_probe_reports_true_when_setupc_exists(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner()

    assert make_backend(runner, str(setupc)).probe() is True


def test_probe_reports_false_when_setupc_is_missing(tmp_path):
    runner = FakeRunner()

    assert make_backend(runner, str(tmp_path / "nope.exe")).probe() is False


def test_probe_reports_false_when_path_is_blank():
    assert Com0comBackend("", runner=FakeRunner()).probe() is False


def test_probe_does_not_run_any_command(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner()

    make_backend(runner, str(setupc)).probe()

    assert runner.commands == []


# ---- list_ports ----


def test_list_ports_parses_the_real_setupc_format(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(0, REAL_LIST_OUTPUT)])

    ports = make_backend(runner, str(setupc)).list_ports()

    assert [port.com_name for port in ports] == ["COM5", "COM7"]
    assert [port.peer for port in ports] == ["COM6", "COM8"]
    assert ports[0].backend_name == "com0com"
    assert ports[0].device_ids == ("CNCA0", "CNCB0")


def test_list_ports_runs_setupc_list(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(0, REAL_LIST_OUTPUT)])

    make_backend(runner, str(setupc)).list_ports()

    assert runner.commands == [[str(setupc), "list"]]


def test_list_ports_returns_empty_list_for_empty_output(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(0, "")])

    assert make_backend(runner, str(setupc)).list_ports() == []


def test_list_ports_returns_empty_list_for_whitespace_output(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(0, "\r\n   \n\n")])

    assert make_backend(runner, str(setupc)).list_ports() == []


def test_list_ports_skips_malformed_lines(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    output = (
        "CNCA0 PortName=COM5\n"
        "这不是一行设备定义\n"
        "CNCB0 PortName=COM6\n"
        "\n"
        "COM9 没有设备名\n"
    )
    runner = FakeRunner([(0, output)])

    ports = make_backend(runner, str(setupc)).list_ports()

    assert [port.com_name for port in ports] == ["COM5"]


def test_list_ports_treats_dash_portname_as_unassigned(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    output = "CNCA0 PortName=- EmuBR=yes\nCNCB0 PortName=- EmuBR=yes\n"
    runner = FakeRunner([(0, output)])

    assert make_backend(runner, str(setupc)).list_ports() == []


def test_list_ports_keeps_a_pair_whose_peer_is_unassigned(tmp_path):
    """一端还没分到 COM 名时，仍按成对报告，peer 是空串而不是 None。

    ADR-0002 否决了单口形态，所以抽象层里 peer 不可缺省；对端暂时没名字
    时用空串表示「还没分配」，端口对本身仍然是一个完整的对。
    """
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    output = "CNCA0 PortName=COM5 EmuBR=yes\nCNCB0 PortName=- EmuBR=yes\n"
    runner = FakeRunner([(0, output)])

    ports = make_backend(runner, str(setupc)).list_ports()

    assert len(ports) == 1
    assert ports[0].com_name == "COM5"
    assert ports[0].peer == ""
    assert ports[0].names == ("COM5",)


def test_list_ports_tolerates_crlf_line_endings(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(0, "CNCA0 PortName=COM5\r\nCNCB0 PortName=COM6\r\n")])

    ports = make_backend(runner, str(setupc)).list_ports()

    assert [(p.com_name, p.peer) for p in ports] == [("COM5", "COM6")]


def test_list_ports_raises_driver_error_on_nonzero_exit(tmp_path):
    setupc = tmp_path / "setupc.exe"
    setupc.write_bytes(b"MZ")
    runner = FakeRunner([(2, "setupc: 拒绝访问。")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, str(setupc)).list_ports()

    assert caught.value.exit_code == 2
    assert "拒绝访问。" in caught.value.output
    assert "拒绝访问。" in str(caught.value)


def test_list_ports_without_setupc_raises_driver_error():
    runner = FakeRunner()

    with pytest.raises(DriverError) as caught:
        Com0comBackend("", runner=runner).list_ports()

    assert runner.commands == []
    assert "setupc" in str(caught.value)


def test_backend_reports_its_identity():
    backend = Com0comBackend(SETUPC, runner=FakeRunner())

    assert backend.name == "com0com"
    assert backend.is_secure_boot_safe() is False
    assert backend.is_secure_boot_safe() is False
