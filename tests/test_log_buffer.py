"""日志视图的非可视核心：50ms 批量合并 + 行数上限（丢弃最旧）。

这些断言只通过 LogBuffer 的公开接口观察行为，不关心 widget 如何渲染。
"""

from remote_serial_tool.core.observer import Direction
from remote_serial_tool.ui.log_view import LogBuffer


def test_empty_buffer_yields_no_batch():
    assert LogBuffer().take_batch() == []


def test_appends_are_coalesced_into_one_batch():
    buf = LogBuffer()

    for text in ("第一行", "第二行", "第三行"):
        buf.append(Direction.SERIAL_TO_TCP, text)

    segments = buf.take_batch()

    assert [s.text for s in segments] == ["第一行\n第二行\n第三行"]


def test_drained_lines_are_not_repeated():
    buf = LogBuffer()
    buf.append(Direction.SERIAL_TO_TCP, "一次")

    buf.take_batch()

    assert buf.take_batch() == []


def test_consecutive_lines_of_one_direction_share_a_segment():
    buf = LogBuffer()
    buf.append(Direction.SERIAL_TO_TCP, "串口1")
    buf.append(Direction.SERIAL_TO_TCP, "串口2")
    buf.append(Direction.TCP_TO_SERIAL, "TCP1")
    buf.append(Direction.SERIAL_TO_TCP, "串口3")

    segments = buf.take_batch()

    assert [(s.direction, s.text) for s in segments] == [
        (Direction.SERIAL_TO_TCP, "串口1\n串口2"),
        (Direction.TCP_TO_SERIAL, "TCP1"),
        (Direction.SERIAL_TO_TCP, "串口3"),
    ]


def test_multiline_text_counts_as_several_lines():
    buf = LogBuffer()

    buf.append(Direction.SERIAL_TO_TCP, "甲\n乙\n丙")

    assert buf.pending_lines == 3
    assert [s.text for s in buf.take_batch()] == ["甲\n乙\n丙"]


def test_blank_lines_are_dropped():
    buf = LogBuffer()

    buf.append(Direction.SERIAL_TO_TCP, "")

    assert buf.pending_lines == 0


def test_buffer_never_holds_more_than_max_lines():
    buf = LogBuffer(max_lines=3)

    for n in range(5):
        buf.append(Direction.SERIAL_TO_TCP, f"行{n}")

    assert buf.pending_lines == 3
    assert buf.dropped_lines == 2


def test_overflow_discards_the_oldest_lines():
    buf = LogBuffer(max_lines=3)

    for n in range(5):
        buf.append(Direction.SERIAL_TO_TCP, f"行{n}")

    assert [s.text for s in buf.take_batch()] == ["行2\n行3\n行4"]


def test_clear_discards_pending_lines():
    buf = LogBuffer()
    buf.append(Direction.SERIAL_TO_TCP, "丢弃我")

    buf.clear()

    assert buf.take_batch() == []


def test_max_lines_can_be_read_back():
    assert LogBuffer(max_lines=1234).max_lines == 1234


def test_default_cap_is_fifty_thousand_lines():
    assert LogBuffer().max_lines == 50000


def test_buffer_stays_at_cap_after_fifty_thousand_lines():
    buf = LogBuffer()

    for n in range(60000):
        buf.append(Direction.SERIAL_TO_TCP, f"行{n}")

    assert buf.pending_lines == 50000
    assert buf.dropped_lines == 10000
    segments = buf.take_batch()
    assert segments[0].text.startswith("行10000\n")
    assert segments[-1].text.endswith("行59999")


# ---- set_max_lines 不该把丢弃计数清零（spec-review C2） ----


def test_restoring_dropped_keeps_the_running_total():
    buf = LogBuffer(max_lines=3)

    for n in range(5):
        buf.append(Direction.SERIAL_TO_TCP, f"行{n}")
    assert buf.dropped_lines == 2

    buf.restore_dropped(buf.dropped_lines)

    assert buf.dropped_lines == 2
