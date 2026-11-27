"""客户端状态行与占用端口取值：状态词、远程地址、计数器、端口下拉框。

状态词是票面要求的那四个：空闲 / 连接中 / 运行中 / 重连中。
"""

from __future__ import annotations

from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import VirtualPort
from remote_serial_tool.ui.client_status import (
    STATE_COLORS,
    choose_occupancy,
    occupy_choices,
    status_line,
)


def test_the_four_states_use_the_words_from_the_ticket():
    assert "空闲" in status_line(TunnelState.IDLE).state_text
    assert "连接中" in status_line(TunnelState.CONNECTING).state_text
    assert "运行中" in status_line(TunnelState.RUNNING).state_text
    assert "重连中" in status_line(TunnelState.RETRYING).state_text


def test_every_state_has_a_label_and_a_colour():
    for state in TunnelState:
        line = status_line(state)
        assert line.state_text
        assert line.color.startswith("#")
        assert line.color == STATE_COLORS[state]


def test_running_is_green_and_idle_is_not():
    assert status_line(TunnelState.RUNNING).color != status_line(TunnelState.IDLE).color


def test_retrying_says_the_virtual_port_stays_open():
    """用户此刻最担心端口消失，状态词要把答案直接给出来。"""
    line = status_line(TunnelState.RETRYING)

    assert "虚拟串口" in line.state_text
    assert "打开" in line.state_text


def test_the_remote_address_appears_in_the_status_line():
    line = status_line(TunnelState.RUNNING, remote="192.168.1.100:8888")

    assert "远程:192.168.1.100:8888" in line.detail


def test_the_occupied_port_appears_in_the_status_line():
    line = status_line(TunnelState.RUNNING, port="COM10")

    assert "占用:COM10" in line.detail


def test_no_remote_address_is_shown_when_not_connected():
    line = status_line(TunnelState.IDLE)

    assert "远程" not in line.detail
    assert "占用" not in line.detail


def test_both_byte_counters_appear():
    stats = TunnelStats(a_to_b_bytes=12, b_to_a_bytes=34)

    line = status_line(TunnelState.RUNNING, stats=stats)

    assert "串口收:12" in line.detail
    assert "TCP收:34" in line.detail


def test_the_reconnect_count_is_only_shown_once_there_has_been_one():
    fresh = status_line(TunnelState.RUNNING, stats=TunnelStats())
    retried = status_line(
        TunnelState.RUNNING, stats=TunnelStats(a_to_b_bytes=1, reconnects=2)
    )

    assert "重连" not in fresh.detail
    assert "重连:2 次" in retried.detail


def test_the_status_text_is_the_state_word_plus_the_detail():
    line = status_line(TunnelState.RUNNING, remote="127.0.0.1:8888")

    assert line.text() == f"{line.state_text}    {line.detail}"


# ---- 端口下拉框：只列可用的虚拟端口 ----

PAIR = VirtualPort(com_name="COM10", peer="COM11", backend_name="hhd")
LONELY = VirtualPort(com_name="COM5", peer="", backend_name="com0com")


def test_both_ends_of_a_pair_can_be_occupied():
    """工具占哪一端都行，所以两个端口名都要出现。"""
    choices = occupy_choices([PAIR])

    assert [c.port for c in choices] == ["COM10", "COM11"]


def test_each_choice_says_which_port_the_third_party_gets():
    choices = occupy_choices([PAIR])

    by_port = {c.port: c for c in choices}
    assert by_port["COM10"].peer == "COM11"
    assert by_port["COM11"].peer == "COM10"


def test_the_choice_label_names_both_ends():
    choices = occupy_choices([PAIR])

    assert choices[0].label == "COM10（对端 COM11）"


def test_a_port_whose_peer_has_no_name_is_still_listed():
    """一端还没分到 COM 名时仍可选，只是提示里没有对端。"""
    choices = occupy_choices([LONELY])

    assert [c.port for c in choices] == ["COM5"]
    assert choices[0].peer == ""
    assert choices[0].label == "COM5"


def test_ports_without_a_name_are_dropped():
    """驱动偶尔会给出未命名的端口，选它只会让用户困惑。"""
    choices = occupy_choices([VirtualPort(com_name="", peer="COM12", backend_name="hhd")])

    assert choices == []


def test_duplicate_ports_are_listed_once():
    choices = occupy_choices([PAIR, PAIR])

    assert [c.port for c in choices] == ["COM10", "COM11"]


def test_choices_are_sorted_by_port_number():
    ports = [
        VirtualPort(com_name="COM12", peer="COM13", backend_name="hhd"),
        VirtualPort(com_name="COM9", peer="COM8", backend_name="hhd"),
    ]

    choices = occupy_choices(ports)

    assert [c.port for c in choices] == ["COM8", "COM9", "COM12", "COM13"]


def test_the_previous_choice_is_kept_when_it_is_still_available():
    choices = occupy_choices([PAIR])

    assert choose_occupancy(choices, "COM11") == "COM11"


def test_the_first_choice_is_used_when_the_previous_one_is_gone():
    choices = occupy_choices([PAIR])

    assert choose_occupancy(choices, "COM99") == "COM10"


def test_no_choice_is_available_without_ports():
    assert choose_occupancy([], "COM10") == ""
