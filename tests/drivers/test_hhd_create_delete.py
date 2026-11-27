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
# 删掉 20 之后：20 没了，21 作为孤立设备还在——这正是实测到的 HHD 行为
ONLY_21_LEFT = "1 local bridges configured on this computer:\nCOM21 <-> COM21\n"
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

def test_delete_removes_both_ends_of_the_pair(rspcli):
    """实测：`-delete N` 只删一端，另一端会变成孤儿设备留在系统里。

    孤儿端口不在 `-list bridge` 里，所以不能先查列表再决定删不删——那样
    会永久跳过它。两端都无条件发删除。用户报的「没成对删除」就是这个。
    """
    runner = FakeRunner(
        [
            (0, ""),            # -delete 20
            (0, ONLY_21_LEFT),  # 复查 20：桥接里已没有它
            (0, ""),            # -delete 21
            (0, GONE),          # 复查 21：桥接里也没有它
        ]
    )
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(PAIR)

    deletes = [command for command in runner.commands if "-delete" in command]
    assert deletes == [[rspcli, "-delete", "20"], [rspcli, "-delete", "21"]]


def test_delete_accepts_a_bare_number_in_the_port_name(rspcli):
    """`12` 与 `COM12` 等价，解析出的端口号一样。"""
    twelve = "1 local bridges configured on this computer:\nCOM12 <-> COM13\n"
    runner = FakeRunner(
        [
            (0, ""),        # -delete 12
            (0, twelve),    # 复查 12：还在（假数据固定返回同一份）
            (0, ""),        # -delete 13
            (0, GONE),      # 复查 13：不在
        ]
    )
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(
        VirtualPort(com_name="12", peer="13", backend_name="hhd")
    )

    deletes = [command for command in runner.commands if "-delete" in command]
    assert deletes == [[rspcli, "-delete", "12"], [rspcli, "-delete", "13"]]


def test_delete_sends_a_delete_for_an_orphan_end_too(rspcli):
    """另一端已经是孤儿（不在 -list 里）时仍要发删除，否则永远清不掉。"""
    runner = FakeRunner([(0, ""), (0, GONE), (0, ""), (0, GONE)])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(PAIR)

    deletes = [command for command in runner.commands if "-delete" in command]
    assert deletes == [[rspcli, "-delete", "20"], [rspcli, "-delete", "21"]]


def test_delete_treats_not_found_as_already_deleted(rspcli):
    """驱动说「这个端口不存在」时不该报错——那一端本来就没了。"""
    runner = FakeRunner([(0, ""), (0, GONE)])
    elevated = FakeRunner([(2147942402, "Operation error: COM21 is not found.")])

    make_backend(runner, elevated, rspcli).delete(PAIR)  # 不抛异常即成功


def test_delete_falls_back_to_the_peer_when_the_name_has_no_number(rspcli):
    runner = FakeRunner([(0, ""), (0, GONE)])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(
        VirtualPort(com_name="", peer="COM21", backend_name="hhd")
    )

    deletes = [command for command in runner.commands if "-delete" in command]
    assert deletes == [[rspcli, "-delete", "21"]]


def test_delete_retries_elevated_when_the_plain_run_is_refused(rspcli):
    runner = FakeRunner(
        [
            (-1, "The requested operation requires elevation"),  # -delete 20 被拒
            (0, ONLY_21_LEFT),                                   # 复查 20
            (0, ""),                                             # -delete 21
            (0, GONE),                                           # 复查 21
        ]
    )
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, rspcli).delete(PAIR)

    assert elevated.commands[0] == [rspcli, "-delete", "20"]


def test_delete_treats_a_vanished_pair_as_success(rspcli):
    runner = FakeRunner([(0, ""), (0, ONLY_21_LEFT), (0, ""), (0, GONE)])
    elevated = FakeRunner()

    make_backend(runner, elevated, rspcli).delete(PAIR)  # 不抛异常即成功


def test_delete_raises_driver_error_carrying_every_attempt(rspcli):
    """一端删不掉就要报错，不能把另一半删掉就当作成功。"""
    runner = FakeRunner(
        [
            (0, STILL_THERE),  # _port_is_present 检查：两端都在
            (-1, "requires elevation"),
            (0, STILL_THERE),  # 删 20 后复查：还在
        ]
    )
    elevated = FakeRunner([(5, "拒绝访问。")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, rspcli).delete(PAIR)

    message = str(caught.value)
    assert "requires elevation" in message
    assert "拒绝访问。" in message
    assert caught.value.exit_code == 5


def test_delete_does_not_claim_success_when_the_followup_list_fails(rspcli):
    runner = FakeRunner([(0, STILL_THERE), (-1, "requires elevation"), (2, "list 不可用")])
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
