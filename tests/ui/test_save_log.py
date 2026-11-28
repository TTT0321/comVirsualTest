"""保存日志按钮（spec 用户故事 21）：对话框拿到路径后必须写出可用文件。"""

from __future__ import annotations

from datetime import datetime

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication, QFileDialog

from remote_serial_tool.config import Config
from remote_serial_tool.core.observer import Direction, DisplayMode
from remote_serial_tool.drivers.base import VirtualPort, VirtualPortBackend
from remote_serial_tool.ui import client_tab, server_tab
from remote_serial_tool.ui.client_tab import ClientTab
from remote_serial_tool.ui.server_tab import ServerTab


def local_stamp(timestamp: float) -> str:
    """按本机时区算出期望的时间戳文本。

    不能写死 `08:00:01`——那假设了 UTC+8，CI 在 UTC 上会渲染成 `00:00:01`。
    这里只钉格式，时区换算交给 datetime。
    """
    moment = datetime.fromtimestamp(timestamp)
    return f"{moment:%H:%M:%S}.{moment.microsecond // 1000:03d}"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class StubBackend(VirtualPortBackend):
    name = "hhd"

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return [VirtualPort(com_name="COM5", peer="COM6", backend_name="hhd")]

    def create(self, com_number: int | None = None) -> VirtualPort:
        return VirtualPort(com_name="COM5", peer="COM6", backend_name="hhd")

    def delete(self, port: VirtualPort) -> None:
        return None

    def is_secure_boot_safe(self) -> bool:
        return True


@pytest.fixture
def client(app):
    tab = ClientTab(Config(), backend=StubBackend())
    yield tab
    tab.deleteLater()


@pytest.fixture
def server(app, monkeypatch):
    # 不让它真去枚举系统串口
    monkeypatch.setattr(server_tab, "enumerate_ports", lambda: [])
    tab = ServerTab(Config())
    yield tab
    tab.deleteLater()


def _choose(monkeypatch, path: str) -> None:
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (path, "")))


def test_the_save_button_exists_on_both_tabs(client, server):
    assert client.save_button.text() == "保存日志"
    assert server.save_button.text() == "保存日志"


def test_saving_writes_the_traffic_the_user_sees(client, tmp_path, monkeypatch):
    client.log_view.set_display_mode(DisplayMode.ASCII)
    client.log_view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"AT+GMR")
    target = tmp_path / "saved.txt"
    _choose(monkeypatch, str(target))

    client.save_log()

    text = target.read_text(encoding="utf-8")
    assert "串口→TCP" in text
    assert "AT+GMR" in text


def test_the_saved_file_keeps_the_timestamp(client, tmp_path, monkeypatch):
    client.log_view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.234, b"\x01")
    target = tmp_path / "saved.txt"
    _choose(monkeypatch, str(target))

    client.save_log()

    assert f"[{local_stamp(1735689601.234)}]" in target.read_text(encoding="utf-8")


def test_cancelling_the_dialog_writes_nothing_and_does_not_complain(client, tmp_path, monkeypatch):
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        client_tab, "warn_nonmodal", lambda parent, title, msg: warnings.append((title, msg))
    )
    _choose(monkeypatch, "")

    client.save_log()

    assert warnings == [], "取消不是失败，不该弹错误"
    assert list(tmp_path.iterdir()) == []


def test_a_write_failure_is_reported_rather_than_swallowed(client, tmp_path, monkeypatch):
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        client_tab, "warn_nonmodal", lambda parent, title, msg: warnings.append((title, msg))
    )
    _choose(monkeypatch, str(tmp_path / "no-such-dir" / "x.txt"))

    client.save_log()

    assert warnings, "写不进去必须告诉用户，否则他以为存好了"
    assert "保存" in warnings[-1][0]


def test_a_successful_save_says_where_it_went(client, tmp_path, monkeypatch):
    target = tmp_path / "saved.txt"
    _choose(monkeypatch, str(target))

    client.save_log()

    assert "已保存" in client.status_label.text()


def test_the_server_tab_saves_too(server, tmp_path, monkeypatch):
    server.log_view.set_display_mode(DisplayMode.ASCII)
    server.log_view.append_traffic(Direction.TCP_TO_SERIAL, 1735689601.0, b"pong")
    target = tmp_path / "server.txt"
    _choose(monkeypatch, str(target))

    server.save_log()

    text = target.read_text(encoding="utf-8")
    assert "pong" in text
    assert "TCP→串口" in text


def test_the_server_tab_shows_the_saved_path(server, tmp_path, monkeypatch):
    target = tmp_path / "server.txt"
    _choose(monkeypatch, str(target))

    server.save_log()

    assert "已保存" in server.status_label.text()


def test_the_server_tab_reports_a_write_failure(server, tmp_path, monkeypatch):
    warnings: list[tuple[str, str]] = []
    monkeypatch.setattr(
        server_tab, "warn_nonmodal", lambda parent, title, msg: warnings.append((title, msg))
    )
    _choose(monkeypatch, str(tmp_path / "nope" / "x.txt"))

    server.save_log()

    assert warnings
    assert "保存" in warnings[-1][0]


def test_the_default_name_is_offered_in_the_dialog(client, monkeypatch):
    seen: list[str] = []

    def fake(parent, caption, directory, filt):
        seen.append(directory)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake))

    client.save_log()

    assert seen and "流量日志-" in seen[0]
    assert seen[0].endswith(".txt")


# ---- 显示模式与方向开关的界面接线（用户故事 19/20） ----


def test_both_tabs_offer_the_three_display_modes(client, server):
    for tab in (client, server):
        labels = [tab.mode_combo.itemText(i) for i in range(tab.mode_combo.count())]
        assert labels == ["ASCII", "HEX", "HEX+ASCII"], labels


def test_the_mode_combo_starts_on_hex(client, server):
    for tab in (client, server):
        assert tab.mode_combo.currentData() is DisplayMode.HEX


def test_choosing_a_mode_changes_the_log_output(client):
    client.mode_combo.setCurrentIndex(client.mode_combo.findData(DisplayMode.ASCII))

    client.log_view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"OK")

    assert "|OK|" in client.log_view.traffic_text()


def test_each_direction_has_its_own_checkbox(client, server):
    for tab in (client, server):
        assert tab.show_serial_check.text() == "串口→TCP"
        assert tab.show_tcp_check.text() == "TCP→串口"
        assert tab.show_serial_check.isChecked()
        assert tab.show_tcp_check.isChecked()


def test_unchecking_one_direction_hides_only_that_one(client):
    client.mode_combo.setCurrentIndex(client.mode_combo.findData(DisplayMode.ASCII))
    client.show_tcp_check.setChecked(False)

    client.log_view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"kept")
    client.log_view.append_traffic(Direction.TCP_TO_SERIAL, 1735689601.0, b"gone")

    text = client.log_view.traffic_text()
    assert "kept" in text
    assert "gone" not in text


def test_rechecking_a_direction_brings_it_back(client):
    client.mode_combo.setCurrentIndex(client.mode_combo.findData(DisplayMode.ASCII))
    client.show_serial_check.setChecked(False)
    client.show_serial_check.setChecked(True)

    client.log_view.append_traffic(Direction.SERIAL_TO_TCP, 1735689601.0, b"again")

    assert "again" in client.log_view.traffic_text()


def test_the_hidden_direction_does_not_show_up_in_the_saved_file(client, tmp_path, monkeypatch):
    """关掉的方向用户就是不想看，保存时也不该出现。"""
    client.mode_combo.setCurrentIndex(client.mode_combo.findData(DisplayMode.ASCII))
    client.show_tcp_check.setChecked(False)
    client.log_view.append_traffic(Direction.TCP_TO_SERIAL, 1735689601.0, b"hidden")
    target = tmp_path / "saved.txt"
    _choose(monkeypatch, str(target))

    client.save_log()

    assert "hidden" not in target.read_text(encoding="utf-8")
