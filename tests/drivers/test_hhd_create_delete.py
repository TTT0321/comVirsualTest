"""HHD 后端：创建与删除。

创建是 `-create bridge --bridge-ports n,n+1`，删除是 `-delete n`（按
端口号，不是设备名）。两者都要提权，所以都走可注入的 elevated runner。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers.base import DriverError, VirtualPort
from remote_serial_tool.drivers.hhd import HhdBackend
from tests.fakes import FakeRunner

BEFORE = "1 local bridges configured on this computer:\nCOM8 <-> COM9\n"
AFTER_ADDED = (
    "2 local bridges configured on this computer:\nCOM8 <-> COM9\nCOM20 <-> COM21\n"
)
STILL_THERE = "1 local bridges configured on this computer:\nCOM20 <-> COM21\n"
GONE = "1 local bridges configured on this computer:\nCOM8 <-> COM9\n"

PAIR = VirtualPort(com_name="COM20", peer="COM21", backend_name="hhd")


@pytest.fixture
def rspcli(tmp_path) -> str:
    path = tmp_path / "rspcli.exe"
    path.write_bytes(b"MZ")
    return str(path)


def make_backend(runner: FakeRunner, elevated: FakeRunner, path: str) -> HhdBackend:
    return HhdBackend(path, runner=runner, elevated_runner=elevated)


# ---- create ----

def test_create_constructs_the_bridge_ports_command(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, rspcli).create(20)

    assert elevated.commands == [
        [rspcli, "-create", "bridge", "--bridge-ports", "20,21"]
    ]


def test_create_without_a_number_lets_the_driver_choose(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, rspcli).create()

    assert elevated.commands == [[rspcli, "-create", "bridge"]]


def test_create_returns_the_pair_the_driver_reports(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, rspcli).create(20)

    assert port.com_name == "COM20"
    assert port.peer == "COM21"
    assert port.backend_name == "hhd"


def test_create_returns_the_new_pair_when_the_driver_assigns_the_number(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, rspcli).create()

    assert (port.com_name, port.peer) == ("COM20", "COM21")


def test_create_raises_driver_error_with_the_raw_output_on_failure(rspcli):
    runner = FakeRunner([(0, BEFORE)])
    elevated = FakeRunner([(2147942402, "Operation error: COM5 is not found.")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, rspcli).create(5)

    assert caught.value.exit_code == 2147942402
    assert "COM5 is not found" in caught.value.output
    assert "COM5 is not found" in str(caught.value)
    assert caught.value.command[-1] == "5,6"


def test_create_does_not_relaunch_the_driver_after_a_failure(rspcli):
    runner = FakeRunner([(0, BEFORE)])
    elevated = FakeRunner([(5, "拒绝访问。")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, rspcli).create(20)

    assert len(elevated.commands) == 1


def test_create_still_reports_success_when_the_followup_list_fails(rspcli):
    runner = FakeRunner([(0, BEFORE), (2, "list 不可用")])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, rspcli).create(20)

    assert (port.com_name, port.peer) == ("COM20", "COM21")


def test_create_returns_the_requested_pair_when_the_driver_lists_nothing_new(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, BEFORE)])
    elevated = FakeRunner([(0, "")])

    port = make_backend(runner, elevated, rspcli).create(20)

    assert (port.com_name, port.peer) == ("COM20", "COM21")


def test_create_uses_the_elevated_runner_not_the_plain_one(rspcli):
    runner = FakeRunner([(0, BEFORE), (0, AFTER_ADDED)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, rspcli).create(20)

    assert [command[1:3] for command in runner.commands] == [
        ["-list", "bridge"],
        ["-list", "bridge"],
    ]
    assert [command[1:3] for command in elevated.commands] == [["-create", "bridge"]]


# ---- delete ----

def test_delete_constructs_the_delete_by_port_number(rspcli):
    runner = FakeRunner([(0, "")])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(PAIR)

    assert runner.commands == [[rspcli, "-delete", "20"]]
    assert elevated.commands == []


def test_delete_accepts_a_bare_number_in_the_port_name(rspcli):
    runner = FakeRunner([(0, "")])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(
        VirtualPort(com_name="12", peer="13", backend_name="hhd")
    )

    assert runner.commands == [[rspcli, "-delete", "12"]]


def test_delete_falls_back_to_the_peer_when_the_name_has_no_number(rspcli):
    runner = FakeRunner([(0, "")])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(
        VirtualPort(com_name="", peer="COM21", backend_name="hhd")
    )

    assert runner.commands == [[rspcli, "-delete", "21"]]


def test_delete_retries_elevated_when_the_plain_run_is_refused(rspcli):
    runner = FakeRunner([(-1, "The requested operation requires elevation")])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, rspcli).delete(PAIR)

    assert runner.commands == [[rspcli, "-delete", "20"]]
    assert elevated.commands == [[rspcli, "-delete", "20"]]


def test_delete_treats_a_vanished_pair_as_success(rspcli):
    # 诊断失败 → 提权失败 → 复查列表发现 COM20 已不在
    runner = FakeRunner([(-1, "requires elevation"), (0, GONE)])
    elevated = FakeRunner([(2147942402, "Operation error: COM20 is not found.")])

    make_backend(runner, elevated, rspcli).delete(PAIR)  # 不抛异常即成功


def test_delete_raises_driver_error_carrying_every_attempt(rspcli):
    runner = FakeRunner([(-1, "requires elevation"), (0, STILL_THERE)])
    elevated = FakeRunner([(5, "拒绝访问。")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, rspcli).delete(PAIR)

    message = str(caught.value)
    assert "requires elevation" in message
    assert "拒绝访问。" in message
    assert caught.value.exit_code == 5
    assert caught.value.command == [rspcli, "-delete", "20"]


def test_delete_does_not_claim_success_when_the_followup_list_fails(rspcli):
    runner = FakeRunner([(-1, "requires elevation"), (2, "list 不可用")])
    elevated = FakeRunner([(5, "拒绝访问。")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, rspcli).delete(PAIR)


def test_delete_reports_a_pair_with_nothing_to_identify_it(rspcli):
    runner = FakeRunner()
    elevated = FakeRunner()

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, rspcli).delete(
            VirtualPort(com_name="", peer="", backend_name="hhd")
        )

    assert runner.commands == []
    assert "端口号" in str(caught.value)


def test_delete_without_rspcli_raises_driver_error():
    with pytest.raises(DriverError) as caught:
        HhdBackend("", runner=FakeRunner()).delete(PAIR)

    assert "rspcli" in str(caught.value)
