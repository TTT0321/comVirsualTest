"""界面词汇（`None`/`1.5`）与配置词汇（`N`/`1`）之间的翻译。"""

from __future__ import annotations

import pytest

from remote_serial_tool.core.serial_ports import (
    parity_from_config,
    parity_to_config,
    stopbits_from_config,
    stopbits_to_config,
)


@pytest.mark.parametrize(
    ("config_value", "name"),
    [("N", "None"), ("E", "Even"), ("O", "Odd"), ("M", "Mark"), ("S", "Space")],
)
def test_parity_survives_a_round_trip_through_the_config(config_value: str, name: str):
    assert parity_from_config(config_value) == name
    assert parity_to_config(name) == config_value


def test_an_unknown_parity_in_the_config_falls_back_to_none():
    assert parity_from_config("?") == "None"
    assert parity_from_config("") == "None"


def test_stopbits_survive_a_round_trip_through_the_config():
    for name in ("1", "1.5", "2"):
        assert stopbits_from_config(stopbits_to_config(name)) == name


def test_stopbits_read_from_an_old_config_file():
    """v5 的配置里停止位是整数。"""
    assert stopbits_from_config(1) == "1"
    assert stopbits_from_config(2) == "2"
    assert stopbits_from_config(1.5) == "1.5"


def test_an_unknown_stopbits_value_falls_back_to_one():
    assert stopbits_from_config(3) == "1"
    assert stopbits_from_config("bogus") == "1"
