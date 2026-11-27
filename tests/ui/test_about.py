"""关于对话框：Qt 版本、LGPL-3.0 声明、用户替换 Qt 库的权利。

这三条是 LGPL 合规的可见部分，缺一条就不算合规。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.ui import about as about_module
from remote_serial_tool.ui.about import AboutDialog, about_notice_text
from remote_serial_tool.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_the_notice_names_the_qt_version_it_was_built_against():
    text = about_notice_text(qt_version="6.12.0", pyside_version="6.12.0")

    assert "6.12.0" in text


def test_the_notice_states_the_lgpl_and_the_right_to_replace_qt():
    text = about_notice_text(qt_version="6.12.0", pyside_version="6.12.0")

    assert "LGPL-3.0" in text, "必须写明 Qt 以 LGPL-3.0 分发"
    assert "替换" in text, "必须写明用户有权替换 Qt 库"
    # 只写「可替换」还不够——要说清怎么替换，否则权利是空的
    assert "Qt6Core.dll" in text


def test_the_notice_points_at_the_qt_sources():
    text = about_notice_text(qt_version="6.12.0", pyside_version="6.12.0")

    assert "download.qt.io" in text or "code.qt.io" in text


def test_the_dialog_shows_the_notice(app):
    dialog = AboutDialog(qt_version="6.12.0", pyside_version="6.12.0")
    try:
        shown = dialog.notice_text()
        assert "LGPL-3.0" in shown
        assert "6.12.0" in shown
    finally:
        dialog.deleteLater()


def test_the_dialog_reports_the_running_qt_version_by_default(app):
    dialog = AboutDialog()
    try:
        assert about_module.running_qt_version() in dialog.notice_text()
    finally:
        dialog.deleteLater()


def test_the_main_window_offers_the_about_dialog(app, monkeypatch, tmp_path):
    monkeypatch.setattr(
        "remote_serial_tool.config.default_config_path", lambda: tmp_path / "config.json"
    )
    opened: list[bool] = []
    monkeypatch.setattr(about_module, "show_about", lambda *a, **k: opened.append(True))

    window = MainWindow(Config())
    try:
        window.about_action.trigger()
    finally:
        window.deleteLater()

    assert opened, "「关于」菜单项没有打开对话框"
