"""服务端状态行：状态词、配色、监听端口、客户端地址与计数器。"""

from __future__ import annotations

from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.ui.server_status import STATE_COLORS, status_line


def test_running_status_says_running_and_shows_the_listen_port():
    line = status_line(TunnelState.RUNNING, port=8888)

    assert "运行中" in line.state_text
    assert "监听:8888" in line.detail


def test_running_is_green_and_stopped_is_not():
    running = status_line(TunnelState.RUNNING, port=8888)
    idle = status_line(TunnelState.IDLE)

    assert running.color == STATE_COLORS[TunnelState.RUNNING]
    assert idle.color != running.color


def test_the_client_address_is_shown_once_a_client_connects():
    line = status_line(TunnelState.RUNNING, port=8888, peer="192.168.1.5:52133")

    assert "客户端:192.168.1.5:52133" in line.detail


def test_no_client_address_is_shown_before_one_connects():
    line = status_line(TunnelState.CONNECTING, port=8888)

    assert "客户端" not in line.detail
    assert "等待客户端连接" in line.state_text


def test_waiting_for_a_client_is_not_described_as_running():
    connecting = status_line(TunnelState.CONNECTING, port=8888)
    running = status_line(TunnelState.RUNNING, port=8888)

    assert connecting.state_text != running.state_text


def test_a_client_disconnect_is_described_as_still_listening():
    line = status_line(TunnelState.RETRYING, port=8888)

    assert "监听" in line.state_text
    assert "断开" in line.state_text


def test_counters_appear_in_the_status_line():
    stats = TunnelStats(a_to_b_bytes=12, b_to_a_bytes=34)

    line = status_line(TunnelState.RUNNING, port=8888, stats=stats)

    assert "串口收:12" in line.detail
    assert "TCP收:34" in line.detail


def test_status_text_is_the_state_word_plus_the_detail():
    line = status_line(TunnelState.RUNNING, port=8888)

    assert line.text() == f"{line.state_text}    {line.detail}"


def test_every_state_has_a_label_and_a_colour():
    for state in TunnelState:
        line = status_line(state)
        assert line.state_text
        assert line.color.startswith("#")
