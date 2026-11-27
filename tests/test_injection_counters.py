"""注入的收发计数：TX 是注入出去的字节，RX 是回送进来的字节。

计数必须按目标分开，因为两个目标的「回送」方向不同：

- 注入到隧道 → 远程端收到 → 回应从 TCP 回来（TCP→串口）
- 注入到虚拟串口 → 第三方程序收到 → 回应经串口进隧道（串口→TCP）

RX 无法归属到某一次注入（回应是连续字节流），因此它按方向累计该目标
对应的那一侧流量——这是旁观数据本来就能给出的信息。
"""

from __future__ import annotations

from remote_serial_tool.core.injection import InjectionCounters, InjectionTarget
from remote_serial_tool.core.observer import Direction


def test_a_fresh_counter_is_all_zeros():
    counters = InjectionCounters()

    assert counters.sent(InjectionTarget.TUNNEL) == 0
    assert counters.sent(InjectionTarget.SERIAL) == 0
    assert counters.received(InjectionTarget.TUNNEL) == 0
    assert counters.received(InjectionTarget.SERIAL) == 0


def test_tx_accumulates_per_target():
    counters = InjectionCounters()

    counters.record_sent(InjectionTarget.TUNNEL, 7)
    counters.record_sent(InjectionTarget.TUNNEL, 3)
    counters.record_sent(InjectionTarget.SERIAL, 5)

    assert counters.sent(InjectionTarget.TUNNEL) == 10
    assert counters.sent(InjectionTarget.SERIAL) == 5


def test_rx_lands_on_the_target_whose_reply_that_direction_is():
    counters = InjectionCounters()

    counters.record_received(Direction.TCP_TO_SERIAL, 4)
    counters.record_received(Direction.SERIAL_TO_TCP, 6)

    assert counters.received(InjectionTarget.TUNNEL) == 4
    assert counters.received(InjectionTarget.SERIAL) == 6


def test_rx_is_accumulated_not_replaced():
    counters = InjectionCounters()

    counters.record_received(Direction.TCP_TO_SERIAL, 4)
    counters.record_received(Direction.TCP_TO_SERIAL, 1)

    assert counters.received(InjectionTarget.TUNNEL) == 5


def test_tx_and_rx_are_independent():
    counters = InjectionCounters()

    counters.record_sent(InjectionTarget.TUNNEL, 9)
    counters.record_received(Direction.TCP_TO_SERIAL, 2)

    assert counters.sent(InjectionTarget.TUNNEL) == 9
    assert counters.received(InjectionTarget.TUNNEL) == 2


def test_a_zero_length_write_does_not_advance_anything():
    counters = InjectionCounters()

    counters.record_sent(InjectionTarget.TUNNEL, 0)
    counters.record_received(Direction.TCP_TO_SERIAL, 0)

    assert counters.sent(InjectionTarget.TUNNEL) == 0
    assert counters.received(InjectionTarget.TUNNEL) == 0


def test_reset_clears_every_target_and_both_halves():
    counters = InjectionCounters()
    counters.record_sent(InjectionTarget.TUNNEL, 1)
    counters.record_sent(InjectionTarget.SERIAL, 2)
    counters.record_received(Direction.TCP_TO_SERIAL, 3)
    counters.record_received(Direction.SERIAL_TO_TCP, 4)

    counters.reset()

    assert counters.sent(InjectionTarget.TUNNEL) == 0
    assert counters.sent(InjectionTarget.SERIAL) == 0
    assert counters.received(InjectionTarget.TUNNEL) == 0
    assert counters.received(InjectionTarget.SERIAL) == 0


def test_the_sent_total_spans_both_targets():
    """状态行要一个总数，不该逼调用方自己把两格加起来。"""
    counters = InjectionCounters()
    counters.record_sent(InjectionTarget.TUNNEL, 3)
    counters.record_sent(InjectionTarget.SERIAL, 4)

    assert counters.sent_total == 7
    assert counters.received_total == 0


def test_the_received_total_spans_both_targets():
    counters = InjectionCounters()
    counters.record_received(Direction.TCP_TO_SERIAL, 3)
    counters.record_received(Direction.SERIAL_TO_TCP, 4)

    assert counters.received_total == 7
    assert counters.sent_total == 0
