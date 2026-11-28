"""注入面板的定时重复发送：按间隔重复，取消立刻停。

定时器用 `QTimer`，不用线程（见 spec「注入」）。为了让测试不必真的等
秒数，面板接受一个可注入的「定时器工厂」：测试里换成手动驱动的替身，
断言的是**行为**——到点发一次、取消后不再发——而不是 QTimer 的内部状态。

widget 本身只做装配；真正的发送逻辑在 `InjectionSender` 里，因此这部分
可以脱离 QApplication 测。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.core.injection import (
    InjectionError,
    InjectionFormat,
    InjectionTarget,
)
from remote_serial_tool.ui.inject_panel import (
    InjectionSender,
    ManualRepeatTimer,
    format_counters,
)


class RecordingService:
    """记录每次注入的 (目标, 字节)，可预设失败。"""

    def __init__(self) -> None:
        self.calls: list[tuple[InjectionTarget | str, bytes]] = []
        self.error: BaseException | None = None

    def inject(self, target, data: bytes) -> int:
        if self.error is not None:
            raise self.error
        self.calls.append((target, data))
        return len(data)


class Harness:
    def __init__(self) -> None:
        self.service: RecordingService | None = RecordingService()
        self.timer = ManualRepeatTimer()
        self.messages: list[str] = []
        self.sender = InjectionSender(
            service_provider=lambda: self.service,
            timer_factory=lambda: self.timer,
            on_message=self.messages.append,
        )

    def send(self, text: str = "AT", **kwargs) -> bool:
        options = dict(
            text=text,
            fmt=InjectionFormat.ASCII,
            target=InjectionTarget.TUNNEL,
        )
        options.update(kwargs)
        return self.sender.send_once(**options)


@pytest.fixture
def harness() -> Harness:
    h = Harness()
    yield h
    h.sender.cancel_repeat()


# ---- 单次发送 ----


def test_a_single_send_writes_the_parsed_bytes_to_the_chosen_target(harness: Harness):
    assert harness.send("AT", fmt=InjectionFormat.ASCII, target=InjectionTarget.SERIAL)

    assert harness.service.calls == [(InjectionTarget.SERIAL, b"AT")]


def test_a_single_send_reports_success_and_the_byte_count(harness: Harness):
    harness.send("AT")

    assert harness.sender.sent_bytes == 2
    assert harness.messages == ["已注入 2 字节到隧道"]


def test_hex_mode_is_parsed_before_sending(harness: Harness):
    harness.send("01 02\n03", fmt=InjectionFormat.HEX)

    assert harness.service.calls == [(InjectionTarget.TUNNEL, b"\x01\x02\x03")]


def test_a_bad_hex_payload_is_reported_and_nothing_is_sent(harness: Harness):
    assert harness.send("012", fmt=InjectionFormat.HEX) is False

    assert harness.service.calls == []
    assert harness.messages and "奇数" in harness.messages[-1]


def test_a_bad_hex_character_is_reported_and_nothing_is_sent(harness: Harness):
    assert harness.send("zz", fmt=InjectionFormat.HEX) is False

    assert harness.service.calls == []
    assert harness.messages and "HEX" in harness.messages[-1]


def test_an_empty_payload_is_refused_with_a_message(harness: Harness):
    """空内容发出去什么也不会发生，用户会以为是连接坏了。"""
    assert harness.send("") is False

    assert harness.service.calls == []
    assert harness.messages and "内容" in harness.messages[-1]


def test_an_empty_hex_payload_is_refused_too(harness: Harness):
    assert harness.send("   \r\n ", fmt=InjectionFormat.HEX) is False

    assert harness.service.calls == []


def test_an_ascii_payload_that_is_only_a_newline_is_allowed(harness: Harness):
    """空文本 + 追加换行 = 一条真正的「空命令行」，不是空内容。"""
    assert harness.send("", append_newline=True) is True

    assert harness.service.calls == [(InjectionTarget.TUNNEL, b"\r\n")]


def test_a_service_error_is_reported_as_a_message_not_an_exception(harness: Harness):
    harness.service.error = InjectionError("尚未连接，无法注入。")

    assert harness.send("AT") is False

    assert "尚未连接" in harness.messages[-1]


def test_sending_without_a_service_is_reported(harness: Harness):
    harness.service = None

    assert harness.send("AT") is False

    assert harness.messages and "连接" in harness.messages[-1]


def test_the_byte_count_accumulates_across_sends(harness: Harness):
    harness.send("AT")
    harness.send("ABC")

    assert harness.sender.sent_bytes == 5


def test_a_failed_send_does_not_advance_the_byte_count(harness: Harness):
    harness.service.error = InjectionError("写失败")

    harness.send("AT")

    assert harness.sender.sent_bytes == 0


# ---- 定时重复 ----


def test_each_tick_sends_exactly_one_more_command(harness: Harness):
    assert harness.sender.start_repeat(
        interval_ms=1000,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )
    after_start = len(harness.service.calls)

    harness.timer.tick()
    assert len(harness.service.calls) == after_start + 1

    harness.timer.tick()
    assert len(harness.service.calls) == after_start + 2
    assert harness.service.calls[0] == (InjectionTarget.TUNNEL, b"AT")


def test_repeat_fires_immediately_once_then_on_each_tick(harness: Harness):
    """按下「开始」要立刻看到效果，而不是等满一个间隔。"""
    harness.sender.start_repeat(
        interval_ms=1000,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    assert len(harness.service.calls) == 1
    harness.timer.tick()
    assert len(harness.service.calls) == 2


def test_repeat_uses_the_configured_interval(harness: Harness):
    harness.sender.start_repeat(
        interval_ms=250,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    assert harness.timer.intervals == [250]
    assert harness.timer.is_active


def test_cancel_stops_the_repeat(harness: Harness):
    harness.sender.start_repeat(
        interval_ms=100,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )
    assert harness.timer.is_active

    harness.sender.cancel_repeat()

    assert not harness.timer.is_active
    assert not harness.sender.is_repeating


def test_cancel_is_idempotent(harness: Harness):
    harness.sender.cancel_repeat()
    harness.sender.cancel_repeat()

    assert not harness.sender.is_repeating


def test_starting_repeat_twice_does_not_leave_two_timers_running(harness: Harness):
    """重开必须先把上一个停掉，否则两个定时器叠加成双倍频率。"""
    harness.sender.start_repeat(
        interval_ms=100,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )
    harness.timer.tick()
    calls_after_first_tick = len(harness.service.calls)

    harness.sender.start_repeat(
        interval_ms=100,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    # 第一个定时器已经被停掉，所以只有「重开时立刻发的那一次」
    assert len(harness.service.calls) == calls_after_first_tick + 1
    assert harness.timer.start_calls == 2
    assert harness.timer.stop_calls >= 1, "重开之前没有先停掉上一个定时器"


def test_a_bad_payload_stops_the_repeat_instead_of_spamming_errors(harness: Harness):
    """内容不合法时继续按秒报错毫无意义，应当停下来让用户改。"""
    harness.sender.start_repeat(
        interval_ms=100,
        text="012",
        fmt=InjectionFormat.HEX,
        target=InjectionTarget.TUNNEL,
    )

    assert not harness.sender.is_repeating
    assert not harness.timer.is_active


def test_a_send_error_stops_the_repeat(harness: Harness):
    harness.service.error = InjectionError("TCP 侧当前没有连接（正在重连）")

    harness.sender.start_repeat(
        interval_ms=100,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    assert not harness.sender.is_repeating
    assert not harness.timer.is_active


def test_the_repeat_payload_is_captured_at_start(harness: Harness):
    """开始之后改输入框不该改变已经跑起来的定时任务的内容。"""
    harness.sender.start_repeat(
        interval_ms=100,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    harness.timer.tick()

    assert harness.service.calls == [
        (InjectionTarget.TUNNEL, b"AT"),
        (InjectionTarget.TUNNEL, b"AT"),
    ]


def test_a_zero_interval_is_clamped_to_something_usable(harness: Harness):
    harness.sender.start_repeat(
        interval_ms=0,
        text="AT",
        fmt=InjectionFormat.ASCII,
        target=InjectionTarget.TUNNEL,
    )

    assert harness.timer.intervals and harness.timer.intervals[0] >= 1


# ---- 计数显示 ----


def test_counters_show_both_targets_tx_and_rx():
    text = format_counters(tunnel_tx=7, tunnel_rx=12, serial_tx=3, serial_rx=0)

    assert "隧道" in text
    assert "虚拟串口" in text
    assert "7" in text and "12" in text and "3" in text
    assert "发" in text and "收" in text


def test_counters_at_zero_still_name_both_targets():
    text = format_counters(tunnel_tx=0, tunnel_rx=0, serial_tx=0, serial_rx=0)

    assert text.count("0") >= 4
