"""HHD 后端：探测安装、解析 `rspcli -list bridge`、列出端口对。

全部经由假 runner，不碰真机。`rspcli.exe` 的 manifest 是
`requireAdministrator`，非提权时连启动都会被 Windows 拒绝，所以真机
验证不在单元测试里做。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers.base import DriverError
from remote_serial_tool.drivers.hhd import HhdBackend, decode_hhd_output
from tests.fakes import FakeRunner

RSPCLI = r"C:\Program Files\HHD Software\Virtual Serial Port Tools\rspcli.exe"

# 实测格式：一行计数头，随后每对一行 `COMx <-> COMy`
REAL_LIST_OUTPUT = (
    "2 local bridges configured on this computer:\n"
    "COM8 <-> COM9\n"
    "COM11 <-> COM12\n"
)


@pytest.fixture
def rspcli(tmp_path) -> str:
    path = tmp_path / "rspcli.exe"
    path.write_bytes(b"MZ")
    return str(path)


def make_backend(runner: FakeRunner, path: str = RSPCLI) -> HhdBackend:
    return HhdBackend(path, runner=runner)


# ---- probe ----

def test_probe_reports_true_when_rspcli_exists(rspcli):
    assert make_backend(FakeRunner(), rspcli).probe() is True


def test_probe_reports_false_when_rspcli_is_missing(tmp_path):
    assert make_backend(FakeRunner(), str(tmp_path / "nope.exe")).probe() is False


def test_probe_reports_false_when_path_is_blank():
    assert HhdBackend("", runner=FakeRunner()).probe() is False


def test_probe_does_not_run_any_command(rspcli):
    runner = FakeRunner()

    make_backend(runner, rspcli).probe()

    assert runner.commands == []


# ---- list_ports ----

def test_list_ports_parses_the_real_rspcli_format(rspcli):
    runner = FakeRunner([(0, REAL_LIST_OUTPUT)])

    ports = make_backend(runner, rspcli).list_ports()

    assert [port.com_name for port in ports] == ["COM8", "COM11"]
    assert [port.peer for port in ports] == ["COM9", "COM12"]
    assert [port.backend_name for port in ports] == ["hhd", "hhd"]


def test_list_ports_runs_the_list_bridge_command(rspcli):
    runner = FakeRunner([(0, REAL_LIST_OUTPUT)])

    make_backend(runner, rspcli).list_ports()

    assert runner.commands == [[rspcli, "-list", "bridge"]]


def test_list_ports_returns_empty_list_for_empty_output(rspcli):
    runner = FakeRunner([(0, "")])

    assert make_backend(runner, rspcli).list_ports() == []


def test_list_ports_returns_empty_list_for_whitespace_output(rspcli):
    runner = FakeRunner([(0, "\r\n   \n\n")])

    assert make_backend(runner, rspcli).list_ports() == []


def test_list_ports_returns_empty_list_when_the_driver_reports_none(rspcli):
    """没有端口对时 rspcli 只打印计数头或一句提示，两者都不该变成端口。"""
    runner = FakeRunner([(0, "0 local bridges configured on this computer:\n")])

    assert make_backend(runner, rspcli).list_ports() == []


def test_list_ports_skips_malformed_lines(rspcli):
    output = (
        "2 local bridges configured on this computer:\n"
        "COM8 <-> COM9\n"
        "这不是一行端口对\n"
        "COM11 只有一个端口\n"
        "COM12 <-> ?\n"
        "\n"
    )
    runner = FakeRunner([(0, output)])

    ports = make_backend(runner, rspcli).list_ports()

    assert [(port.com_name, port.peer) for port in ports] == [("COM8", "COM9")]


def test_list_ports_tolerates_crlf_line_endings(rspcli):
    output = "1 local bridges configured on this computer:\r\nCOM8 <-> COM9\r\n"
    runner = FakeRunner([(0, output)])

    ports = make_backend(runner, rspcli).list_ports()

    assert [(port.com_name, port.peer) for port in ports] == [("COM8", "COM9")]


def test_list_ports_tolerates_spacing_variations(rspcli):
    output = "COM8<->COM9\nCOM11  <->  COM12\n"
    runner = FakeRunner([(0, output)])

    ports = make_backend(runner, rspcli).list_ports()

    assert [(port.com_name, port.peer) for port in ports] == [
        ("COM8", "COM9"),
        ("COM11", "COM12"),
    ]


def test_list_ports_raises_driver_error_carrying_the_hresult(rspcli):
    runner = FakeRunner([(2147942402, "Operation error: COM5 is not found.\n")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, rspcli).list_ports()

    assert caught.value.exit_code == 2147942402
    assert "COM5 is not found" in caught.value.output
    assert "COM5 is not found" in str(caught.value)


def test_list_ports_explains_that_elevation_is_required(rspcli):
    runner = FakeRunner(
        [(-1, "OSError: [WinError 740] 请求的操作需要提升。")]
    )

    with pytest.raises(DriverError) as caught:
        make_backend(runner, rspcli).list_ports()

    assert "管理员" in str(caught.value)


def test_list_ports_without_rspcli_raises_driver_error():
    runner = FakeRunner()

    with pytest.raises(DriverError) as caught:
        HhdBackend("", runner=runner).list_ports()

    assert runner.commands == []
    assert "rspcli" in str(caught.value)


def test_backend_reports_its_identity():
    backend = HhdBackend(RSPCLI, runner=FakeRunner())

    assert backend.name == "hhd"
    assert backend.is_secure_boot_safe() is True
    assert backend.is_secure_boot_safe() is True


# ---- 输出编码 ----

def test_gbk_output_is_decoded():
    """中文 Windows 上 rspcli 的报错可能是 GBK。"""
    raw = "操作错误：找不到端口 COM5。".encode("gbk")

    assert decode_hhd_output(raw) == "操作错误：找不到端口 COM5。"


def test_utf8_output_is_decoded():
    raw = "Operation error: COM5 is not found.".encode("utf-8")

    assert decode_hhd_output(raw) == "Operation error: COM5 is not found."


def test_utf8_output_with_chinese_is_not_mangled():
    """先试 UTF-8，成功就不该再走 GBK——否则中文会变成乱码。"""
    raw = "成功创建：COM8 <-> COM9。".encode("utf-8")

    assert decode_hhd_output(raw) == "成功创建：COM8 <-> COM9。"


def test_undecodable_bytes_do_not_raise():
    raw = b"\xff\xfe\x00\x01 bad"

    assert isinstance(decode_hhd_output(raw), str)
