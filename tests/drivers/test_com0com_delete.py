"""com0com 后端：删除端口对。

实测确认（com0com 2.2.2.0 x64 签名版，2026-11-28）：`setupc remove` 只认
**端口对的数字索引**——`remove 1` 删掉 CNCA1/CNCB1。`remove PortName=COMx`
与 `remove CNCA1` 都回 `Invalid command`。

而且 `remove` 必须提权：非提权运行静默失败（退出码 1、无任何输出），
所以这里不做非提权诊断——那种"诊断"什么也拿不到。

提权进程的输出也不经管道，所以成功与否以**复查列表**为准。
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


def test_delete_uses_the_numeric_index_from_the_device_name(setupc):
    """CNCA1 → `remove 1`。这是唯一被驱动接受的删除形式。"""
    runner = FakeRunner([(0, GONE)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert elevated.commands == [[setupc, "remove", "1"]]


def test_delete_is_always_elevated(setupc):
    """非提权 remove 静默失败，所以一次都不能走非提权路径。"""
    runner = FakeRunner([(0, GONE)])
    elevated = FakeRunner([(0, "")])

    make_backend(runner, elevated, setupc).delete(PAIR)

    assert runner.remove_targets() == []


def test_delete_derives_the_index_from_either_side_of_the_pair(setupc):
    """设备名顺序不保证，取第一个能解析出索引的。"""
    runner = FakeRunner([(0, GONE)])
    elevated = FakeRunner([(0, "")])

    reversed_pair = VirtualPort(
        com_name="COM5",
        peer="COM6",
        backend_name="com0com",
        device_ids=("CNCB7", "CNCA7"),
    )
    make_backend(runner, elevated, setupc).delete(reversed_pair)

    assert elevated.commands == [[setupc, "remove", "7"]]


def test_delete_treats_a_vanished_pair_as_success(setupc):
    """提权输出拿不到，只能复查列表；端口对消失即成功。"""
    runner = FakeRunner([(0, GONE)])
    elevated = FakeRunner([(1, "")])  # 即使退出码非零

    make_backend(runner, elevated, setupc).delete(PAIR)  # 不抛异常即成功


def test_delete_raises_when_the_pair_survives(setupc):
    runner = FakeRunner([(0, STILL_THERE)])
    elevated = FakeRunner([(5, "")])

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, setupc).delete(PAIR)

    assert caught.value.exit_code == 5
    assert "仍然存在" in str(caught.value)


def test_delete_does_not_claim_success_when_the_followup_list_fails(setupc):
    """看不到不等于删掉了。复查失败时必须报错。"""
    runner = FakeRunner([(2, "list 不可用")])
    elevated = FakeRunner([(0, "")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, setupc).delete(PAIR)


def test_delete_falls_back_to_the_port_name_when_device_ids_are_unknown(setupc):
    """没有设备名就没有索引。退回端口名让驱动自己报错，好过什么都不试。"""
    named = VirtualPort(com_name="COM5", peer="COM6", backend_name="com0com")
    runner = FakeRunner([(0, STILL_THERE)])
    elevated = FakeRunner([(2, "")])

    with pytest.raises(DriverError):
        make_backend(runner, elevated, setupc).delete(named)

    assert elevated.commands == [[setupc, "remove", "PortName=COM5"]]


def test_delete_reports_a_pair_with_nothing_to_identify_it(setupc):
    runner = FakeRunner()
    elevated = FakeRunner()

    with pytest.raises(DriverError) as caught:
        make_backend(runner, elevated, setupc).delete(
            VirtualPort(com_name="", peer="", backend_name="com0com")
        )

    assert runner.commands == []
    assert elevated.commands == []
    assert "驱动设备名" in str(caught.value)
