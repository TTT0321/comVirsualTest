"""串口枚举与参数映射：不依赖真实端口，枚举来源可注入。"""

from __future__ import annotations

import serial

from remote_serial_tool.core.serial_ports import (
    BAUDRATES,
    BYTESIZES,
    PARITIES,
    STOPBITS,
    SerialPortInfo,
    SerialSettings,
    enumerate_ports,
)

import pytest


class _Entry:
    """模拟 list_ports.comports() 返回的 ListPortInfo。"""

    def __init__(self, device: str, description: str = "") -> None:
        self.device = device
        self.description = description


# ---- 枚举 ----


def test_enumeration_reports_device_and_description():
    ports = enumerate_ports(lambda: [_Entry("COM3", "USB-SERIAL CH340")])

    assert ports == [SerialPortInfo("COM3", "USB-SERIAL CH340")]


def test_enumeration_of_an_empty_system_is_an_empty_list():
    assert enumerate_ports(lambda: []) == []


def test_enumeration_survives_a_failing_provider():
    def boom():
        raise OSError("注册表读不出来")

    assert enumerate_ports(boom) == []


def test_enumeration_skips_entries_without_a_device_name():
    ports = enumerate_ports(lambda: [_Entry("", "幽灵"), _Entry("COM7")])

    assert [p.device for p in ports] == ["COM7"]


def test_enumeration_does_not_need_an_argument():
    """缺省走 serial.tools.list_ports，本机至少能返回一个列表而不抛异常。"""
    assert isinstance(enumerate_ports(), list)


# ---- 参数映射 ----


@pytest.mark.parametrize(
    ("name", "constant"),
    [("None", serial.PARITY_NONE), ("Even", serial.PARITY_EVEN), ("Odd", serial.PARITY_ODD)],
)
def test_parity_names_map_to_pyserial_constants(name: str, constant: str):
    assert SerialSettings("COM3", parity=name).parity_constant == constant


def test_mark_and_space_parity_are_offered():
    assert {"Mark", "Space"} <= set(PARITIES)


def test_stopbits_are_translated_to_floats():
    assert SerialSettings("COM3", stopbits="1").stopbits_constant == 1
    assert SerialSettings("COM3", stopbits="1.5").stopbits_constant == 1.5
    assert SerialSettings("COM3", stopbits="2").stopbits_constant == 2


def test_the_offered_choices_cover_the_common_driver_board_settings():
    assert 115200 in BAUDRATES
    assert set(BYTESIZES) == {5, 6, 7, 8}
    assert set(STOPBITS) == {"1", "1.5", "2"}


def test_describe_is_a_compact_parameter_summary():
    settings = SerialSettings("COM3", baudrate=9600, bytesize=7, parity="Even", stopbits="2")

    assert settings.describe() == "COM3 9600 7/E/2"


def test_an_empty_device_name_is_rejected():
    with pytest.raises(ValueError):
        SerialSettings("")


def test_unknown_parity_or_stopbits_are_rejected():
    with pytest.raises(ValueError):
        SerialSettings("COM3", parity="Bogus")
    with pytest.raises(ValueError):
        SerialSettings("COM3", stopbits="3")


def test_port_info_is_readable_without_a_description():
    assert str(SerialPortInfo("COM5")) == "COM5"
    assert str(SerialPortInfo("COM5", "USB")) == "COM5 — USB"
