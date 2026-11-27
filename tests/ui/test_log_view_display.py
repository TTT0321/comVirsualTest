"""LogView 的显示设置与行数上限（spec 用户故事 19/20，spec-review C2）。

LogBuffer 的批量与截断逻辑另有 tests/test_log_buffer.py；这里只测 widget
这一层：显示设置真的接到了缓冲上，改上限不会把丢弃计数清零。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.core.observer import Direction, DisplayMode
from remote_serial_tool.ui.log_view import LogView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def view(app):
    widget = LogView(10)
    yield widget
    widget.deleteLater()


def test_the_view_starts_in_hex_with_both_directions_on(view):
    assert view.display_mode is DisplayMode.HEX
    assert view.display.shows(Direction.SERIAL_TO_TCP)
    assert view.display.shows(Direction.TCP_TO_SERIAL)


def test_switching_mode_changes_what_new_lines_look_like(view):
    view.set_display_mode(DisplayMode.ASCII)

    view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"OK")
    view.flush()

    assert "|OK|" in view.toPlainText()


def test_a_hidden_direction_never_reaches_the_text(view):
    view.set_display_mode(DisplayMode.ASCII)
    view.set_direction_shown(Direction.TCP_TO_SERIAL, False)

    view.append_traffic(Direction.TCP_TO_SERIAL, 1735689601.0, b"hidden")
    view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"shown")
    view.flush()

    text = view.toPlainText()
    assert "shown" in text
    assert "hidden" not in text


def test_directions_can_be_toggled_back_on(view):
    view.set_display_mode(DisplayMode.ASCII)
    view.set_direction_shown(Direction.SERIAL_TO_TCP, False)
    view.set_direction_shown(Direction.SERIAL_TO_TCP, True)

    view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"back")
    view.flush()

    assert "back" in view.toPlainText()


def test_traffic_text_flushes_pending_lines_first(view):
    """50ms 批量窗口里的行也算用户看到的流量，保存时不该丢。"""
    view.set_display_mode(DisplayMode.ASCII)
    view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"last")

    assert "last" in view.traffic_text()


# ---- set_max_lines 保留丢弃计数（C2） ----


def test_changing_the_cap_does_not_reset_the_dropped_count(view):
    view.set_max_lines(3)
    for n in range(5):
        view.append_line(Direction.SERIAL_TO_TCP, f"行{n}")
    assert view.buffer.dropped_lines == 2

    view.set_max_lines(100)

    assert view.buffer.dropped_lines == 2, "改上限不该把「一共丢了多少行」清零"
    assert view.buffer.max_lines == 100


def test_changing_the_cap_keeps_the_pending_lines(view):
    view.set_max_lines(100)
    view.append_line(Direction.SERIAL_TO_TCP, "留下")

    view.set_max_lines(200)

    view.flush()
    assert "留下" in view.toPlainText()


def test_lowering_the_cap_trims_the_pending_lines_to_the_new_limit(view):
    view.set_max_lines(100)
    for n in range(6):
        view.append_line(Direction.SERIAL_TO_TCP, f"行{n}")

    view.set_max_lines(2)

    assert view.buffer.pending_lines == 2
    view.flush()
    text = view.toPlainText()
    assert "行5" in text
    assert "行0" not in text


def test_clear_log_empties_both_buffer_and_text(view):
    view.append_line(Direction.SERIAL_TO_TCP, "清掉")
    view.flush()

    view.clear_log()

    assert view.buffer.pending_lines == 0
    assert view.toPlainText() == ""
