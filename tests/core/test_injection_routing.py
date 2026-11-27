"""注入的两个目标必须真的不同：写隧道只到 TCP 侧，写虚拟串口只到串口侧。

这是本票的核心行为。两个目标一旦被合并成一个「发送」，第三方程序就会
看到本该只发给远程端的数据，或者反之——用户调试时会被这个假象带偏。

测试分两层：

- `Tunnel.write_to_b()`：用两条 FakeTransport，断言字节只落在 B 侧；
- `ClientService.inject()`：A 侧是内存串口、B 侧是 127.0.0.1 的真实
  socket，断言字节只落在被指定的那一侧。

注入不是中继流量，因此它**不**进隧道的字节计数、也不产生旁观事件——
旁观按定义只展示隧道里流动的字节。
"""

from __future__ import annotations

import socket

import pytest

from remote_serial_tool.core.client_service import ClientService
from remote_serial_tool.core.injection import (
    InjectionError,
    InjectionTarget,
    reply_direction,
)
from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.serial_ports import SerialSettings
from remote_serial_tool.core.tunnel import Tunnel, TunnelState, TunnelWriteError
from tests.fakes import FakeTransport, ManualScheduler, VirtualClock, wait_for

from tests.core.test_client_service import RemoteEnd
from tests.core.test_serial_transport import FakeSerial


# ---- 隧道层：写 B 侧 ----


class TunnelHarness:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.scheduler = ManualScheduler(self.clock)
        self.a = FakeTransport("A")
        self.b = FakeTransport("B")
        self.traffic: list[tuple[Direction, float, bytes]] = []
        self.tunnel = Tunnel(
            self.a,
            lambda: self.b,
            clock=self.clock.now,
            scheduler=self.scheduler,
            on_traffic=lambda d, ts, data: self.traffic.append((d, ts, data)),
        )

    def start_running(self) -> "TunnelHarness":
        self.tunnel.start()
        assert wait_for(lambda: self.tunnel.state is TunnelState.RUNNING)
        return self


@pytest.fixture
def tunnel_harness():
    h = TunnelHarness()
    yield h
    h.tunnel.stop()


def test_writing_to_the_tunnel_lands_on_the_b_side_only(tunnel_harness: TunnelHarness):
    tunnel_harness.start_running()

    written = tunnel_harness.tunnel.write_to_b(b"*IDN?\r\n")

    assert written == 7
    assert tunnel_harness.b.written_bytes() == b"*IDN?\r\n"
    assert tunnel_harness.a.written == [], "写隧道不该碰虚拟串口那一侧"


def test_writing_to_the_tunnel_does_not_show_up_as_relayed_traffic(
    tunnel_harness: TunnelHarness,
):
    """注入不是中继，旁观事件与字节计数都不该因它变化。"""
    tunnel_harness.start_running()

    tunnel_harness.tunnel.write_to_b(b"\x01\x02")

    assert tunnel_harness.traffic == []
    assert tunnel_harness.tunnel.stats().total_bytes == 0


def test_writing_to_the_tunnel_before_start_raises(tunnel_harness: TunnelHarness):
    with pytest.raises(TunnelWriteError):
        tunnel_harness.tunnel.write_to_b(b"\x01")


def test_writing_to_the_tunnel_while_retrying_raises(tunnel_harness: TunnelHarness):
    """没有 B 侧可用时不能假装写成功——字节会凭空消失。"""
    tunnel_harness.start_running()
    tunnel_harness.b.push_eof()
    assert wait_for(lambda: tunnel_harness.tunnel.state is TunnelState.RETRYING)

    with pytest.raises(TunnelWriteError):
        tunnel_harness.tunnel.write_to_b(b"\x01")


def test_writing_an_empty_payload_is_harmless(tunnel_harness: TunnelHarness):
    tunnel_harness.start_running()

    assert tunnel_harness.tunnel.write_to_b(b"") == 0


# ---- 服务层：两个目标 ----


class ServiceHarness:
    def __init__(self) -> None:
        self.serials: list[FakeSerial] = []
        self.remote = RemoteEnd()
        self.clock = VirtualClock()
        self.scheduler = ManualScheduler(self.clock)
        self.traffic: list[tuple[Direction, float, bytes]] = []
        self.service = ClientService(
            SerialSettings("COM_TEST", 115200, 8, "None", "1"),
            "127.0.0.1",
            self.remote.port,
            serial_factory=self._factory,
            scheduler=self.scheduler,
            clock=self.clock.now,
            on_traffic=lambda d, ts, data: self.traffic.append((d, ts, data)),
        )

    def _factory(self, **kwargs):
        fake = FakeSerial(kwargs.get("port", "COM_TEST"))
        fake.settings = kwargs
        self.serials.append(fake)
        return fake

    @property
    def serial(self) -> FakeSerial:
        assert self.serials, "串口从未被打开"
        return self.serials[-1]

    def start_running(self) -> "ServiceHarness":
        self.service.start()
        assert wait_for(
            lambda: self.service.state is TunnelState.RUNNING, timeout=5.0
        ), f"隧道没有进入 Running，当前是 {self.service.state}"
        return self

    def close(self) -> None:
        self.service.stop()
        self.remote.close()


@pytest.fixture
def service_harness():
    h = ServiceHarness()
    yield h
    h.close()


def test_injecting_to_the_tunnel_reaches_the_remote_end_only(
    service_harness: ServiceHarness,
):
    """注入到隧道：远程端收到，第三方程序（串口对端）收不到。"""
    service_harness.start_running()
    peer = service_harness.remote.connection()

    written = service_harness.service.inject(InjectionTarget.TUNNEL, b"*IDN?\r\n")

    assert written == 7
    assert peer.recv(16) == b"*IDN?\r\n"
    assert service_harness.serial.written == [], "注入到隧道却写进了虚拟串口"


def test_injecting_to_the_virtual_serial_port_reaches_the_third_party_only(
    service_harness: ServiceHarness,
):
    """注入到虚拟串口：写进工具占用的那一端，远程端收不到。"""
    service_harness.start_running()
    peer = service_harness.remote.connection()
    peer.settimeout(0.3)

    written = service_harness.service.inject(InjectionTarget.SERIAL, b"\xaa\x55")

    assert written == 2
    assert service_harness.serial.written == [b"\xaa\x55"]
    with pytest.raises(socket.timeout):
        peer.recv(16)


def test_the_two_targets_do_not_share_a_code_path(service_harness: ServiceHarness):
    """同一条命令发到两个目标，落点必须互不相同。"""
    service_harness.start_running()
    peer = service_harness.remote.connection()
    peer.settimeout(0.3)

    service_harness.service.inject(InjectionTarget.SERIAL, b"to-third-party")
    assert service_harness.serial.written == [b"to-third-party"]

    service_harness.service.inject(InjectionTarget.TUNNEL, b"to-remote")
    assert peer.recv(32) == b"to-remote"
    assert service_harness.serial.written == [b"to-third-party"]


def test_injection_is_not_counted_as_relayed_traffic(service_harness: ServiceHarness):
    service_harness.start_running()
    service_harness.remote.connection()

    service_harness.service.inject(InjectionTarget.TUNNEL, b"abc")
    service_harness.service.inject(InjectionTarget.SERIAL, b"de")

    stats = service_harness.service.stats()
    assert stats.total_bytes == 0
    assert service_harness.traffic == []


def test_injecting_before_start_reports_a_usable_message():
    service = ClientService(SerialSettings("COM_TEST"), "127.0.0.1", 1)

    with pytest.raises(InjectionError) as caught:
        service.inject(InjectionTarget.SERIAL, b"\x01")

    assert "连接" in str(caught.value)


def test_injecting_to_the_tunnel_without_a_connection_reports_a_usable_message(
    service_harness: ServiceHarness,
):
    """重连中隧道还在，但 TCP 侧没有连接——必须说清楚，而不是静默丢字节。"""
    service_harness.start_running()
    service_harness.remote.drop()
    assert wait_for(lambda: service_harness.service.state is TunnelState.RETRYING)

    with pytest.raises(InjectionError) as caught:
        service_harness.service.inject(InjectionTarget.TUNNEL, b"\x01")

    assert "重连" in str(caught.value) or "连接" in str(caught.value)


def test_a_target_may_be_named_by_its_value(service_harness: ServiceHarness):
    """界面把下拉框的字符串直接传进来，服务层负责解释它。"""
    service_harness.start_running()

    assert service_harness.service.inject("serial", b"\x01") == 1
    assert service_harness.serial.written == [b"\x01"]


def test_an_unknown_target_is_refused(service_harness: ServiceHarness):
    service_harness.start_running()

    with pytest.raises(InjectionError):
        service_harness.service.inject("nowhere", b"\x01")


# ---- 目标与方向的对应关系（界面用它取回送计数） ----


def test_each_target_has_its_own_reply_direction():
    assert reply_direction(InjectionTarget.TUNNEL) is Direction.TCP_TO_SERIAL
    assert reply_direction(InjectionTarget.SERIAL) is Direction.SERIAL_TO_TCP


def test_target_labels_are_the_ones_the_ui_shows():
    assert InjectionTarget.TUNNEL.label == "隧道"
    assert InjectionTarget.SERIAL.label == "虚拟串口"
