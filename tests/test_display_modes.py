"""三种显示模式（spec 用户故事 19）：ASCII / HEX / HEX+ASCII。

HEX 的输出形状被 test_traffic_format.py 钉住，这里补上另外两种，以及
「方向开关关掉后既不上屏也不进日志」（用户故事 20）。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from remote_serial_tool.core.observer import (
    DEFAULT_DISPLAY_MODE,
    Direction,
    DisplayMode,
    TrafficDisplay,
    ascii_text,
    format_payload,
    format_traffic_line,
)

TIMESTAMP = 1735689601.234
DATA = b"AT+GMR\r\n"


def local_stamp(timestamp: float) -> str:
    """按本机时区算出期望的时间戳文本。

    不能写死 `08:00:01`——那假设了 UTC+8。CI 跑在 UTC 上，同一个时间戳会
    渲染成 `00:00:01`。这里独立算一遍本地时刻，只钉格式（HH:MM:SS.mmm），
    不钉时区；时区换算本身是 datetime 的事，不该由这个测试来验证。
    """
    moment = datetime.fromtimestamp(timestamp)
    return f"{moment:%H:%M:%S}.{moment.microsecond // 1000:03d}"


def test_the_default_mode_is_still_hex():
    """默认不能变：此前唯一的模式就是 HEX，旧日志的读法要能延续。"""
    assert DEFAULT_DISPLAY_MODE is DisplayMode.HEX
    assert TrafficDisplay().mode is DisplayMode.HEX


def test_hex_mode_is_what_the_tool_has_always_shown():
    line = format_traffic_line(Direction.SERIAL_TO_TCP, TIMESTAMP, DATA, DisplayMode.HEX)

    assert line.endswith("  41 54 2B 47 4D 52 0D 0A")


def test_ascii_mode_shows_the_text_between_pipes():
    line = format_traffic_line(Direction.SERIAL_TO_TCP, TIMESTAMP, b"AT+GMR", DisplayMode.ASCII)

    assert line.endswith("  |AT+GMR|")


def test_ascii_mode_keeps_the_byte_count_visible():
    """不可打印字节替换成点而不是丢掉，长度才能和 HEX 对照。"""
    text = ascii_text(b"A\x00B\r\n")

    assert text == "A.B.."
    assert len(text) == 5


def test_hex_ascii_mode_shows_both_forms():
    line = format_traffic_line(Direction.SERIAL_TO_TCP, TIMESTAMP, b"AT+GMR", DisplayMode.HEX_ASCII)

    assert line.endswith("  41 54 2B 47 4D 52  |AT+GMR|")


def test_all_three_modes_keep_the_stamp_and_direction():
    for mode in DisplayMode:
        line = format_traffic_line(Direction.TCP_TO_SERIAL, TIMESTAMP, b"\x01", mode)
        assert line.startswith(f"[{local_stamp(TIMESTAMP)}] TCP→串口  ")


def test_every_mode_has_a_label_for_the_dropdown():
    assert [mode.label for mode in DisplayMode] == ["ASCII", "HEX", "HEX+ASCII"]


def test_an_unknown_mode_is_rejected_rather_than_guessed():
    with pytest.raises(ValueError):
        format_payload(b"\x01", "hex")  # type: ignore[arg-type]


# ---- 方向开关（spec 用户故事 20） ----


def test_both_directions_are_shown_by_default():
    display = TrafficDisplay()

    assert display.shows(Direction.SERIAL_TO_TCP)
    assert display.shows(Direction.TCP_TO_SERIAL)


def test_each_direction_can_be_hidden_on_its_own():
    display = TrafficDisplay()
    display.set_shown(Direction.SERIAL_TO_TCP, False)

    assert not display.shows(Direction.SERIAL_TO_TCP)
    assert display.shows(Direction.TCP_TO_SERIAL)


def test_a_hidden_direction_formats_to_nothing():
    display = TrafficDisplay(show_tcp_to_serial=False)

    assert display.format(Direction.TCP_TO_SERIAL, TIMESTAMP, DATA) is None
    assert display.format(Direction.SERIAL_TO_TCP, TIMESTAMP, DATA) is not None


def test_hiding_one_direction_does_not_change_the_other_ones_text():
    display = TrafficDisplay(mode=DisplayMode.ASCII, show_tcp_to_serial=False)

    assert display.format(Direction.SERIAL_TO_TCP, TIMESTAMP, b"OK") == (
        f"[{local_stamp(TIMESTAMP)}] 串口→TCP  |OK|"
    )
