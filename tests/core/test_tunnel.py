"""隧道的行为契约：全部通过假传输与虚拟时钟观察外部行为。"""

from __future__ import annotations

import threading

import pytest

from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.tunnel import Tunnel, TunnelState
from tests.fakes import FakeTransport, ManualScheduler, VirtualClock, wait_for

RETRY_INTERVAL = 3.0


class Harness:
    """把隧道、它的两条假传输、虚拟时钟和手动调度器绑在一起。"""

    def __init__(self, open_b=None, on_state=None, on_traffic=None) -> None:
        self.clock = VirtualClock()
        self.scheduler = ManualScheduler(self.clock)
        self.a = FakeTransport("A")
        self.created: list[FakeTransport] = []
        self._open_b = open_b
        self.tunnel = Tunnel(
            self.a,
            self._factory,
            clock=self.clock.now,
            scheduler=self.scheduler,
            on_state=on_state,
            on_traffic=on_traffic,
        )

    def _factory(self) -> FakeTransport:
        if self._open_b is not None:
            return self._open_b(len(self.created), self.created)
        b = FakeTransport(f"B{len(self.created)}")
        self.created.append(b)
        return b

    @property
    def b(self) -> FakeTransport:
        assert self.created, "还没有建立过 B 侧传输"
        return self.created[-1]

    def start_running(self) -> "Harness":
        self.tunnel.start()
        assert wait_for(lambda: self.tunnel.state is TunnelState.RUNNING), (
            f"隧道没有进入 Running，当前是 {self.tunnel.state}"
        )
        return self

    def kill_b(self) -> None:
        self.b.push_eof()


@pytest.fixture
def harness() -> Harness:
    h = Harness()
    yield h
    h.tunnel.stop()


# ---- 字节透传 ----


def test_bytes_written_to_a_appear_at_b(harness: Harness) -> None:
    harness.start_running()

    harness.a.push(b"\xaa\x55\x01\x02")

    assert wait_for(lambda: harness.b.written_bytes() == b"\xaa\x55\x01\x02")


def test_bytes_written_to_b_appear_at_a(harness: Harness) -> None:
    harness.start_running()

    harness.b.push(b"\xaa\x55\x0f\x3c")

    assert wait_for(lambda: harness.a.written_bytes() == b"\xaa\x55\x0f\x3c")


def test_fragmented_writes_keep_their_order(harness: Harness) -> None:
    harness.start_running()

    for chunk in (b"\x01", b"\x02\x03", b"\x04"):
        harness.a.push(chunk)

    assert wait_for(lambda: harness.a.written_bytes() == b"")
    assert wait_for(lambda: harness.b.written_bytes() == b"\x01\x02\x03\x04")


def test_bytes_cross_in_both_directions_at_once(harness: Harness) -> None:
    harness.start_running()

    harness.a.push(b"from-a")
    harness.b.push(b"from-b")

    assert wait_for(lambda: harness.b.written_bytes() == b"from-a")
    assert wait_for(lambda: harness.a.written_bytes() == b"from-b")


# ---- 关闭传播 ----


def test_closing_a_propagates_a_close_to_b(harness: Harness) -> None:
    harness.start_running()

    harness.a.push_eof()

    assert wait_for(lambda: harness.b.is_closed), "A 侧关闭后 B 侧没有收到关闭"
    assert wait_for(lambda: harness.tunnel.state is TunnelState.IDLE)


# ---- 状态机 ----


def test_states_go_idle_connecting_running() -> None:
    seen: list[tuple[TunnelState, TunnelState]] = []
    harness = Harness(on_state=lambda old, new: seen.append((old, new)))
    try:
        assert harness.tunnel.state is TunnelState.IDLE
        harness.start_running()
    finally:
        harness.tunnel.stop()

    transitions = [new for _, new in seen]
    assert transitions[0] is TunnelState.CONNECTING
    assert TunnelState.RUNNING in transitions


def test_disconnect_moves_to_retrying() -> None:
    harness = Harness()
    try:
        harness.start_running()
        harness.kill_b()

        assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)
    finally:
        harness.tunnel.stop()


# ---- 关键断言：Retrying 期间 A 侧保持打开 ----


def test_retrying_keeps_the_virtual_serial_side_open() -> None:
    harness = Harness()
    try:
        harness.start_running()
        harness.kill_b()
        assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)

        assert not harness.a.is_closed, "Retrying 期间 A 侧被关闭了——第三方程序会看到端口消失"
        assert harness.a.close_calls == 0
    finally:
        harness.tunnel.stop()


def test_retrying_keeps_a_open_across_repeated_failures() -> None:
    harness = Harness()
    try:
        harness.start_running()
        for attempt in range(3):
            harness.kill_b()
            assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)
            assert harness.a.close_calls == 0, (
                f"第 {attempt + 1} 次 Retrying 期间 A 侧被关闭了"
            )
            harness.scheduler.advance_and_run(RETRY_INTERVAL)
            assert wait_for(lambda: harness.tunnel.state is TunnelState.RUNNING)
            assert harness.a.close_calls == 0, (
                f"第 {attempt + 1} 次重连期间 A 侧被关闭了"
            )
    finally:
        harness.tunnel.stop()


# ---- 重连 ----


def test_retry_happens_after_three_seconds(harness: Harness) -> None:
    harness.start_running()
    harness.kill_b()
    assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)

    assert harness.scheduler.pending_delays() == [RETRY_INTERVAL]


def test_retry_rebuilds_b_and_returns_to_running(harness: Harness) -> None:
    harness.start_running()
    harness.kill_b()
    assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)

    harness.scheduler.advance_and_run(RETRY_INTERVAL)

    assert wait_for(lambda: harness.tunnel.state is TunnelState.RUNNING)
    assert len(harness.created) == 2, "重连应该建立一条新的 B 侧传输"


def test_traffic_flows_again_on_the_rebuilt_b(harness: Harness) -> None:
    harness.start_running()
    harness.kill_b()
    assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)
    harness.scheduler.advance_and_run(RETRY_INTERVAL)
    assert wait_for(lambda: harness.tunnel.state is TunnelState.RUNNING)

    harness.a.push(b"after-reconnect")

    assert wait_for(lambda: harness.created[-1].written_bytes() == b"after-reconnect")


def test_retry_is_infinite(harness: Harness) -> None:
    harness.start_running()

    for attempt in range(5):
        harness.kill_b()
        assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING), (
            f"第 {attempt + 1} 次断开后没有进入 Retrying"
        )
        assert harness.scheduler.pending_delays() == [RETRY_INTERVAL], (
            f"第 {attempt + 1} 次断开后没有按 3 秒调度重试"
        )
        harness.scheduler.advance_and_run(RETRY_INTERVAL)
        assert wait_for(lambda: harness.tunnel.state is TunnelState.RUNNING)


# ---- 异常路径 ----


def test_read_error_moves_to_retrying_instead_of_crashing() -> None:
    harness = Harness()
    try:
        harness.start_running()
        harness.b.read_error = OSError("网线被拔了")

        assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)
        assert harness.a.close_calls == 0
    finally:
        harness.tunnel.stop()


def test_failed_connect_moves_to_retrying() -> None:
    def refuse(index: int, created: list[FakeTransport]) -> FakeTransport:
        raise ConnectionRefusedError("服务端不在")

    harness = Harness(open_b=refuse)
    try:
        harness.tunnel.start()

        assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)
        assert harness.scheduler.pending_delays() == [RETRY_INTERVAL]
    finally:
        harness.tunnel.stop()


# ---- stop() ----


@pytest.mark.parametrize("when", ["idle", "connecting", "running", "retrying"])
def test_stop_returns_to_idle_from_every_state(when: str) -> None:
    harness = Harness()
    try:
        if when != "idle":
            if when == "connecting":
                harness.tunnel.start()
            else:
                harness.start_running()
            if when == "retrying":
                harness.kill_b()
                assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)

        harness.tunnel.stop()

        assert harness.tunnel.state is TunnelState.IDLE
    finally:
        harness.tunnel.stop()


def test_stop_leaves_no_threads_behind() -> None:
    before = set(threading.enumerate())
    harness = Harness()
    harness.start_running()
    harness.kill_b()
    assert wait_for(lambda: harness.tunnel.state is TunnelState.RETRYING)

    harness.tunnel.stop()

    leaked = [
        t for t in set(threading.enumerate()) - before if t.is_alive() and "tunnel" in t.name.lower()
    ]
    assert leaked == [], f"stop() 之后残留线程：{leaked}"


def test_stop_is_idempotent(harness: Harness) -> None:
    harness.start_running()

    harness.tunnel.stop()
    harness.tunnel.stop()

    assert harness.tunnel.state is TunnelState.IDLE


def test_stop_before_start_does_not_touch_the_transport(harness: Harness) -> None:
    """没启动过就 stop()，A 侧归调用方所有，隧道不该动它。"""
    harness.tunnel.stop()

    assert harness.tunnel.state is TunnelState.IDLE
    assert harness.a.close_calls == 0


# ---- 旁观回调与计数 ----


def test_traffic_callback_reports_direction_timestamp_and_data() -> None:
    seen: list[tuple[Direction, float, bytes]] = []
    harness = Harness(on_traffic=lambda d, ts, data: seen.append((d, ts, data)))
    try:
        harness.clock.advance(10.0)
        harness.start_running()

        harness.a.push(b"ping")
        assert wait_for(
            lambda: any(d is Direction.SERIAL_TO_TCP for d, _, _ in seen)
        )

        harness.b.push(b"pong")
        assert wait_for(
            lambda: any(d is Direction.TCP_TO_SERIAL for d, _, _ in seen)
        )
    finally:
        harness.tunnel.stop()

    serial_to_tcp = [item for item in seen if item[0] is Direction.SERIAL_TO_TCP]
    tcp_to_serial = [item for item in seen if item[0] is Direction.TCP_TO_SERIAL]
    assert serial_to_tcp[0][2] == b"ping"
    assert tcp_to_serial[0][2] == b"pong"
    assert serial_to_tcp[0][1] >= 10.0


def test_counters_accumulate_in_both_directions(harness: Harness) -> None:
    harness.start_running()

    harness.a.push(b"12345")
    harness.b.push(b"678")
    assert wait_for(lambda: harness.b.written_bytes() == b"12345")
    assert wait_for(lambda: harness.a.written_bytes() == b"678")

    stats = harness.tunnel.stats()
    assert stats.a_to_b_bytes == 5
    assert stats.b_to_a_bytes == 3


# ---- 不依赖 Qt ----


def test_tunnel_module_does_not_pull_in_qt() -> None:
    import subprocess
    import sys

    code = (
        "import sys; import remote_serial_tool.core.tunnel;"
        "bad=[m for m in sys.modules if m.startswith('PySide6') or m=='PyQt5'];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"tunnel 间接依赖了 Qt：{result.stdout}{result.stderr}"


def test_harness_sanity(harness: Harness) -> None:
    """防止上面的断言因为夹具本身出错而空转。"""
    assert isinstance(harness.tunnel, Tunnel)
