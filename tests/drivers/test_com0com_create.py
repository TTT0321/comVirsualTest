"""com0com 后端：创建端口对。"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers.base import DriverError
from remote_serial_tool.drivers.com0com import Com0comBackend
from tests.fakes import FakeRunner

SETUPC = r"C:\Program Files (x86)\com0com\setupc.exe"

BEFORE = "CNCA0 PortName=COM3 EmuBR=yes\nCNCB0 PortName=COM4 EmuBR=yes\n"
AFTER_ADDED = BEFORE + "CNCA1 PortName=COM5 EmuBR=yes\nCNCB1 PortName=COM6 EmuBR=yes\n"


@pytest.fixture
def setupc(tmp_path) -> str:
    """后端要求 setupc.exe 存在才肯干活，这里造一个空壳。"""
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    return str(path)


def make_backend(runner: FakeRunner, elevated: FakeRunner, path: str) -> Com0comBackend:
    return Com0comBackend(path, runner=runner, elevated_runner=elevated)


def test_create_constructs_the_install_command_for_a_requested_number(setupc):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).create(5)

    assert elevated.commands == [
        [setupc, "install", "PortName=COM5", "PortName=COM6"]
    ]


def test_create_without_a_number_lets_the_driver_choose(setupc):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).create()

    assert elevated.commands == [[setupc, "install"]]


def test_create_returns_the_pair_the_driver_reports(setupc):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, setupc).create(5)

    assert port.com_name == "COM5"
    assert port.peer == "COM6"
    assert port.backend_name == "com0com"
    assert port.device_ids == ("CNCA1", "CNCB1")


def test_create_returns_the_new_pair_when_the_driver_assigns_the_number(setupc):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, setupc).create()

    assert (port.com_name, port.peer) == ("COM5", "COM6")


def test_create_raises_driver_error_with_the_raw_output_on_failure(setupc):
    runner = FakeRunner([(0, BEFORE)])
    elevated = FakeRunner([(5, "setupc: 安装失败，端口已被占用。")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, setupc).create(5)

    assert caught.value.exit_code == 5
    assert "端口已被占用。" in caught.value.output
    assert "端口已被占用。" in str(caught.value)
    assert caught.value.command[-2:] == ["PortName=COM5", "PortName=COM6"]


def test_create_does_not_relaunch_the_driver_after_a_failure(setupc):
    runner = FakeRunner([(0, BEFORE)])
    elevated = FakeRunner([(5, "拒绝访问。")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, setupc).create(5)

    assert len(elevated.commands) == 1


def test_create_still_reports_success_when_the_followup_list_fails(setupc):
    runner = FakeRunner([(0, BEFORE), (2, "list 不可用")])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, setupc).create(5)

    assert port.com_name == "COM5"
    assert port.peer == "COM6"


def test_create_returns_the_requested_pair_when_the_driver_lists_nothing_new(setupc):
    runner = FakeRunner([(0, BEFORE), (0, BEFORE)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, setupc).create(5)

    assert port.com_name == "COM5"
    assert port.peer == "COM6"
    assert port.device_ids == ()


def test_create_uses_the_elevated_runner_not_the_plain_one(setupc):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).create(5)

    assert [command[1] for command in runner.commands] == ["list", "list"]
    assert [command[1] for command in elevated.commands] == ["install"]
