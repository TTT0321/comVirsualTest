"""流量行的文本形状：时间戳 + 方向标记 + 字节的十六进制。

服务端与客户端的流量区共用这一种行格式，所以它是一段纯函数，不碰 widget。
"""

from datetime import datetime

from remote_serial_tool.core.observer import Direction, format_traffic_line


def _at(hour: int, minute: int, second: int, micro: int = 0) -> float:
    """构造本机时区下的一个时刻，让断言与机器时区无关。"""
    return datetime(2026, 11, 28, hour, minute, second, micro).timestamp()


def test_line_carries_time_direction_marker_and_hex_bytes():
    line = format_traffic_line(
        Direction.SERIAL_TO_TCP, _at(12, 0, 1, 234000), b"\xaa\x55\x01\x02"
    )

    assert line == "[12:00:01.234] 串口→TCP  AA 55 01 02"


def test_the_two_directions_are_marked_differently():
    ts = _at(9, 30, 0)

    from_serial = format_traffic_line(Direction.SERIAL_TO_TCP, ts, b"\x01")
    to_serial = format_traffic_line(Direction.TCP_TO_SERIAL, ts, b"\x01")

    assert from_serial != to_serial
    assert "串口→TCP" in from_serial
    assert "TCP→串口" in to_serial


def test_hex_is_uppercase_and_space_separated():
    line = format_traffic_line(Direction.TCP_TO_SERIAL, _at(0, 0, 0), b"\x0f\x3c")

    assert "0F 3C" in line


def test_milliseconds_never_roll_over_to_a_thousand():
    """四舍五入到毫秒不能写出 .1000。"""
    line = format_traffic_line(
        Direction.SERIAL_TO_TCP, _at(12, 0, 1, 999900), b"\x00"
    )

    assert ".1000" not in line
    assert line.startswith("[12:00:0")
