"""串口被占用 / 不存在时的错误映射。

pyserial 在 Windows 上把 Win32 错误包成一条 `SerialException("could not
open port 'COM8': PermissionError(13, ...)")`，errno 与 winerror 都是空的。
因此判定只能看消息里嵌入的异常类名与 Win32 错误码。这段判定必须能在
没有真实端口的前提下被测出来，所以它对「抛什么异常」这件事只做纯文本判断。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.core.serial_ports import (
    SerialPortBusyError,
    SerialPortMissingError,
    classify_open_error,
)


def _busy() -> Exception:
    """真实 pyserial 在端口被占用时抛出的那条异常的样子。"""
    return OSError("could not open port 'COM8': PermissionError(13, '拒绝访问。', None, 5)")


def _missing() -> Exception:
    return OSError(
        "could not open port 'COM42': FileNotFoundError(2, '系统找不到指定的文件。', None, 2)"
    )


def test_a_busy_port_is_reported_as_a_port_conflict():
    error = classify_open_error("COM8", _busy())

    assert isinstance(error, SerialPortBusyError)
    assert "COM8" in str(error)
    assert "占用" in str(error)


def test_a_busy_port_message_names_the_port_and_does_not_leak_the_raw_traceback():
    message = str(classify_open_error("COM8", _busy()))

    assert "PermissionError" not in message
    assert "Traceback" not in message


def test_a_missing_port_is_a_different_error_from_a_busy_one():
    error = classify_open_error("COM42", _missing())

    assert isinstance(error, SerialPortMissingError)
    assert not isinstance(error, SerialPortBusyError)
    assert "COM42" in str(error)


def test_the_busy_and_missing_messages_are_distinguishable_by_the_user():
    busy = str(classify_open_error("COM8", _busy()))
    missing = str(classify_open_error("COM42", _missing()))

    assert busy != missing


@pytest.mark.parametrize("winerror", [5, 32])
def test_access_denied_and_sharing_violation_both_mean_busy(winerror: int):
    raw = OSError(f"could not open port 'COM3': OSError(None, 'x', None, {winerror})")

    assert isinstance(classify_open_error("COM3", raw), SerialPortBusyError)


@pytest.mark.parametrize("winerror", [2, 3])
def test_file_not_found_and_path_not_found_both_mean_missing(winerror: int):
    raw = OSError(f"could not open port 'COM3': OSError(None, 'x', None, {winerror})")

    assert isinstance(classify_open_error("COM3", raw), SerialPortMissingError)


def test_an_unrecognised_failure_still_names_the_port():
    error = classify_open_error("COM3", ValueError("驱动炸了"))

    assert "COM3" in str(error)
    assert "驱动炸了" in str(error)


def test_the_original_exception_is_kept_for_diagnosis():
    raw = _busy()

    assert classify_open_error("COM8", raw).__cause__ is raw
