"""com0com 后端：删除端口对的三语法兜底。

`setupc remove` 在不同版本/安装环境里接受的参数形式不一，所以按
`PortName=COMx` → `CNCAx` → `CNCBx` 依次尝试；先做一次非提权诊断
运行拿到驱动真实报错，再逐个提权重试，全部失败后复查 `list`，
端口对已消失也算成功。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers.base import DriverError, VirtualPort
from remote_serial_tool.drivers.com0com import Com0comBackend
from tests.fakes import FakeRunner

PAIR = VirtualPort(
    com_name="COM5",
    peer="COM6",
    backend_name="com0com",
    device_ids=("CNCA1", "CNCB1"),
)

STILL_THERE = "CNCA1 PortName=COM5 EmuBR=yes\nCNCB1 PortName=COM6 EmuBR=yes\n"
GONE = "CNCA0 PortName=COM3 EmuBR=yes\nCNCB0 PortName=COM4 EmuBR=yes\n"


@pytest.fixture
def setupc(tmp_path) -> str:
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    return str(path)


def make_backend(runner: FakeRunner, elevated: FakeRunner, path: str) -> Com0comBackend:
    return Com0comBackend(path, runner=runner, elevated_runner=elevated)


def test_delete_succeeds_on_the_first_non_elevated_attempt(setupc):
    runner = FakeRunner([(0, "")])
    elevated = FakeRunner()

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert runner.commands == [[setupc, "remove", "PortName=COM5"]]
    assert elevated.commands == []


def test_delete_falls_back_through_all_three_syntaxes(setupc):
    # 非提权诊断三次 + 提权三次 + 最后复查 list
    runner = FakeRunner(
        [
            (2, "语法错误"),
            (2, "语法错误"),
            (2, "语法错误"),
            (0, GONE),
        ]
    )
    elevated = FakeRunner([(2, "拒绝访问。"), (2, "拒绝访问。"), (2, "拒绝访问。")])

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert runner.remove_targets() == ["PortName=COM5", "CNCA1", "CNCB1"]
    assert elevated.commands == [
        [setupc, "remove", "PortName=COM5"],
        [setupc, "remove", "CNCA1"],
        [setupc, "remove", "CNCB1"],
    ]


def test_delete_succeeds_when_an_elevated_retry_works(setupc):
    runner = FakeRunner([(2, "语法错误"), (2, "语法错误"), (2, "语法错误")])
    elevated = FakeRunner([(2, "拒绝访问。"), (0, "")])

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert elevated.commands[-1] == [setupc, "remove", "CNCA1"]
    assert len(elevated.commands) == 2


def test_delete_treats_a_vanished_pair_as_success(setupc):
    runner = FakeRunner(
        [
            (2, "语法错误"),
            (2, "语法错误"),
            (2, "语法错误"),
            (0, GONE),
        ]
    )
    elevated = FakeRunner([(2, "拒绝访问。"), (2, "拒绝访问。"), (2, "拒绝访问。")])

    make_backend(runner, elevated, setupc).delete(PAIR)  # 不抛异常即成功


def test_delete_raises_driver_error_carrying_every_attempt(setupc):
    runner = FakeRunner(
        [
            (2, "未知参数 PortName=COM5"),
            (2, "未知设备 CNCA1"),
            (2, "未知设备 CNCB1"),
            (0, STILL_THERE),
        ]
    )
    elevated = FakeRunner(
        [
            (5, "拒绝访问。"),
            (5, "设备正在使用。"),
            (5, "设备正在使用。"),
        ]
    )

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, setupc).delete(PAIR)

    message = str(caught.value)
    assert "未知参数 PortName=COM5" in message
    assert "未知设备 CNCA1" in message
    assert "拒绝访问。" in message
    assert "设备正在使用。" in message
    assert caught.value.exit_code == 5


def test_delete_retries_every_syntax_even_after_a_permission_error(setupc):
    """权限拒绝也要把三种语法试完——错误可能只是第一种形式不被接受。"""
    runner = FakeRunner([(5, "拒绝访问。"), (5, "拒绝访问。"), (5, "拒绝访问。")])
    elevated = FakeRunner(
        [
            (5, "拒绝访问。"),
            (0, "已删除 CNCA1"),
        ]
    )

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert runner.remove_targets() == ["PortName=COM5", "CNCA1", "CNCB1"]
    assert len(elevated.commands) == 2


def test_delete_skips_the_portname_syntax_when_the_port_has_no_name(setupc):
    unnamed = VirtualPort(
        com_name="", peer="", backend_name="com0com", device_ids=("CNCA1", "CNCB1")
    )
    runner = FakeRunner([(2, "语法错误"), (2, "语法错误"), (0, GONE)])
    elevated = FakeRunner([(2, "拒绝访问。"), (2, "拒绝访问。")])

    make_backend(runner, elevated, setupc).delete(unnamed)

    assert runner.remove_targets() == ["CNCA1", "CNCB1"]


def test_delete_uses_only_the_port_name_when_device_ids_are_unknown(setupc):
    named = VirtualPort(com_name="COM5", peer="COM6", backend_name="com0com")
    runner = FakeRunner([(2, "语法错误"), (2, "语法错误"), (0, STILL_THERE)])
    elevated = FakeRunner([(2, "拒绝访问。"), (2, "拒绝访问。")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, setupc).delete(named)

    assert runner.remove_targets() == ["PortName=COM5"]
    assert elevated.commands == [[setupc, "remove", "PortName=COM5"]]


def test_delete_reports_a_pair_with_nothing_to_identify_it(setupc):
    runner = FakeRunner()
    elevated = FakeRunner()

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, setupc).delete(
            VirtualPort(com_name="", peer="", backend_name="com0com")
        )

    assert runner.commands == []
    assert "驱动设备名" in str(caught.value)


def test_delete_does_not_claim_success_when_the_followup_list_fails(setupc):
    runner = FakeRunner(
        [
            (2, "语法错误"),
            (2, "语法错误"),
            (2, "语法错误"),
            (2, "list 不可用"),
        ]
    )
    elevated = FakeRunner([(2, "拒绝访问。"), (2, "拒绝访问。"), (2, "拒绝访问。")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, setupc).delete(PAIR)


def test_delete_diagnostic_run_is_not_elevated(setupc):
    runner = FakeRunner([(2, "语法错误"), (2, "语法错误"), (2, "语法错误"), (0, GONE)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert [command[1] for command in runner.commands] == [
        "remove",
        "remove",
        "remove",
    ]
