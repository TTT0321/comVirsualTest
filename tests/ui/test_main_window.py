"""主窗口的收尾：两个 Tab 都要被停掉，否则关闭窗口会留孤儿线程。

这里只钉住装配顺序——各 Tab 自身的启停行为在各自的测试里。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_closing_the_window_shuts_both_tabs_down(app, monkeypatch, tmp_path):
    calls: list[str] = []
    monkeypatch.setattr(
        "remote_serial_tool.config.default_config_path", lambda: tmp_path / "config.json"
    )

    window = MainWindow(Config())
    monkeypatch.setattr(window.client_tab, "shutdown", lambda: calls.append("client"))
    monkeypatch.setattr(window.server_tab, "shutdown", lambda: calls.append("server"))
    try:
        window.close()
    finally:
        window.deleteLater()

    assert "client" in calls, "关闭窗口时客户端 Tab 没被停掉——会留孤儿线程"
    assert "server" in calls


def test_the_client_tab_is_reachable_from_the_main_window(app):
    window = MainWindow(Config())
    try:
        assert window.client_tab is not None
        assert window.tabs.count() == 2
    finally:
        window.deleteLater()
