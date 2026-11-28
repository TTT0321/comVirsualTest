"""客户端 Tab 的错误展示：失败时给的是驱动原文，不是通用错误。

UI 整体按 spec 走手工验收，这里只钉住一个容易退化的行为——驱动报错
必须原样到达用户眼前。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.drivers import detect
from remote_serial_tool.drivers.base import DriverError, VirtualPort, VirtualPortBackend
from remote_serial_tool.ui import client_tab
from remote_serial_tool.ui.client_tab import ClientTab

RAW = "setupc: 删除失败 —— 设备 CNCA1 正在被进程 4321 占用。"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialogs(monkeypatch):
    """拦下提示框，收集 (标题, 正文)。

    提示走 `ui.dialogs` 里的非模态实现，所以拦那里而不是 QMessageBox 的
    静态方法——静态方法是模态阻塞的，真弹出来会把测试挂死。
    """
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(
        client_tab, "warn_nonmodal", lambda parent, title, text: shown.append((title, text))
    )
    monkeypatch.setattr(
        client_tab, "info_nonmodal", lambda parent, title, text: shown.append((title, text))
    )
    return shown


class FailingBackend(VirtualPortBackend):
    name = "com0com"

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return [
            VirtualPort(
                com_name="COM5",
                peer="COM6",
                backend_name=self.name,
                device_ids=("CNCA1",),
            )
        ]

    def create(self, com_number: int | None = None) -> VirtualPort:
        raise DriverError("创建虚拟串口对失败", exit_code=5, output=RAW)

    def delete(self, port: VirtualPort) -> None:
        raise DriverError("删除虚拟串口对失败", exit_code=5, output=RAW)

    def is_secure_boot_safe(self) -> bool:
        return False


class StubBackend(FailingBackend):
    """按后端名返回固定端口，用来观察切换是否真的重建了后端。"""

    def __init__(self, name: str, ports: list[VirtualPort]) -> None:
        self.name = name
        self._ports = ports

    def list_ports(self) -> list[VirtualPort]:
        return list(self._ports)

    def is_secure_boot_safe(self) -> bool:
        return self.name == "hhd"


def test_create_failure_shows_the_raw_driver_output(app, dialogs):
    tab = ClientTab(Config(), backend=FailingBackend())

    tab._on_create()

    assert dialogs, "失败必须弹窗"
    title, body = dialogs[-1]
    assert "创建" in title
    assert RAW in body
    tab.deleteLater()


def test_delete_failure_shows_the_raw_driver_output(app, dialogs):
    tab = ClientTab(Config(), backend=FailingBackend())
    tab.port_list.setCurrentRow(0)

    tab._on_delete()

    title, body = dialogs[-1]
    assert "删除" in title
    assert RAW in body
    tab.deleteLater()


def test_secure_boot_banner_is_hidden_for_a_safe_backend(app):
    class SafeBackend(FailingBackend):
        def is_secure_boot_safe(self) -> bool:
            return True

    tab = ClientTab(Config(), backend=SafeBackend())

    assert not tab.warning_banner.isVisibleTo(tab)
    tab.deleteLater()


def test_secure_boot_banner_is_shown_for_com0com(app):
    tab = ClientTab(Config(), backend=FailingBackend())

    assert tab.warning_banner.isVisibleTo(tab)
    assert "FLIGHTSIGNING" in tab.warning_banner.text()
    tab.deleteLater()


def test_failed_list_marks_the_list_as_unreadable_instead_of_empty(app):
    """读不到端口对 ≠ 没有端口对。

    空列表会让「明明建过的端口对消失」看起来像工具坏了。失败时列表里要
    有一行明确说明读不到，而且这一行不可选中（选它没有意义）。
    """

    class BrokenList(FailingBackend):
        def list_ports(self) -> list[VirtualPort]:
            raise DriverError("setupc list 失败", exit_code=2, output="拒绝访问。")

    tab = ClientTab(Config(), backend=BrokenList())

    assert tab.port_list.count() == 1
    assert "无法读取" in tab.port_list.item(0).text()
    assert tab.delete_button.isEnabled() is False
    tab.deleteLater()


def test_a_genuinely_empty_list_shows_nothing(app):
    """确实没有端口对时不该出现「无法读取」那行。"""

    class EmptyList(FailingBackend):
        def list_ports(self) -> list[VirtualPort]:
            return []

    tab = ClientTab(Config(), backend=EmptyList())

    assert tab.port_list.count() == 0
    tab.deleteLater()


def test_failed_list_explains_itself_instead_of_showing_a_silent_empty_list(app, dialogs):
    """HHD 未提权时列举必然失败；空列表不解释会被读成「没有端口对」。"""
    raw = "rspcli -list bridge 失败：rspcli 需要管理员权限才能运行。"

    class BrokenList(FailingBackend):
        def list_ports(self) -> list[VirtualPort]:
            raise DriverError(raw, exit_code=-1, output="WinError 740")

    tab = ClientTab(Config(), backend=BrokenList())

    assert raw in tab.status_label.text()
    assert dialogs == [], "列举失败是常态，不该弹模态对话框"
    tab.deleteLater()


def test_a_successful_refresh_clears_a_previous_list_error(app):
    class FlakyBackend(FailingBackend):
        broken = True

        def list_ports(self) -> list[VirtualPort]:
            if self.broken:
                raise DriverError("rspcli -list bridge 失败", exit_code=-1)
            return [VirtualPort(com_name="COM8", peer="COM9", backend_name="hhd")]

    backend = FlakyBackend()
    tab = ClientTab(Config(), backend=backend)
    assert tab.status_label.text() != ""

    backend.broken = False
    tab.refresh_ports()

    assert tab.status_label.text() == ""
    assert tab.port_list.count() == 1
    tab.deleteLater()


# ---- 后端切换 ----


def test_both_backends_are_selectable_and_hhd_comes_first(app):
    tab = ClientTab(Config(), backend=FailingBackend())

    labels = [tab.backend_combo.itemText(i) for i in range(tab.backend_combo.count())]
    values = [tab.backend_combo.itemData(i) for i in range(tab.backend_combo.count())]

    assert values == ["hhd", "com0com"]
    assert labels == ["HHD", "com0com"]
    tab.deleteLater()


def test_the_configured_backend_is_preselected(app):
    tab = ClientTab(Config(backend="com0com"), backend=FailingBackend())

    assert tab.backend_combo.currentData() == "com0com"
    tab.deleteLater()


def test_switching_backend_rebuilds_it_and_refreshes_the_port_list(app, monkeypatch):
    """切后端必须重新列举——两个后端的端口集合本来就不一样。"""
    hhd_ports = [VirtualPort(com_name="COM8", peer="COM9", backend_name="hhd")]
    com_ports = [VirtualPort(com_name="COM5", peer="COM6", backend_name="com0com")]
    built: list[str] = []

    def fake_make_backend(name, path="", **kwargs):
        built.append(name)
        return StubBackend(name, hhd_ports if name == "hhd" else com_ports)

    monkeypatch.setattr(client_tab, "make_backend", fake_make_backend)
    tab = ClientTab(Config(backend="com0com"))

    assert [tab.port_list.item(i).text() for i in range(tab.port_list.count())] == ["COM5  ↔  COM6"]

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("hhd"))

    assert built[-1] == "hhd"
    assert [tab.port_list.item(i).text() for i in range(tab.port_list.count())] == ["COM8  ↔  COM9"]
    tab.deleteLater()


def test_switching_to_hhd_hides_the_warning_banner(app, monkeypatch):
    def fake_make_backend(name, path="", **kwargs):
        return StubBackend(name, [])

    monkeypatch.setattr(client_tab, "make_backend", fake_make_backend)
    tab = ClientTab(Config(backend="com0com"))

    assert tab.warning_banner.isVisibleTo(tab)

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("hhd"))

    assert not tab.warning_banner.isVisibleTo(tab)
    tab.deleteLater()


def test_switching_back_to_com0com_shows_the_warning_banner_again(app, monkeypatch):
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    tab = ClientTab(Config(backend="hhd"))

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("com0com"))

    assert tab.warning_banner.isVisibleTo(tab)
    tab.deleteLater()


def test_the_driver_path_label_follows_the_backend(app, monkeypatch):
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    tab = ClientTab(Config(backend="hhd"))

    assert "rspcli.exe" in tab.path_label.text()

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("com0com"))

    assert "setupc.exe" in tab.path_label.text()
    tab.deleteLater()


def test_switching_backend_does_not_carry_the_other_backends_path_over(app, monkeypatch):
    """两个后端的可执行文件不同名，路径输入框不能把上一个的路径留着。"""
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    tab = ClientTab(Config(backend="com0com", backend_path=r"C:\com0com\setupc.exe"))

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("hhd"))

    assert tab.path_edit.text() == ""
    tab.deleteLater()


def test_sync_config_persists_the_selected_backend(app, monkeypatch):
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    config = Config(backend="com0com")
    tab = ClientTab(config)

    tab.backend_combo.setCurrentIndex(tab.backend_combo.findData("hhd"))
    tab.sync_config()

    assert config.backend == "hhd"
    tab.deleteLater()


def test_resolved_backend_path_uses_the_explicit_path_when_it_exists(app, tmp_path, monkeypatch):
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    rspcli = tmp_path / "rspcli.exe"
    rspcli.write_bytes(b"MZ")
    tab = ClientTab(Config(backend="hhd", backend_path=str(rspcli)))

    assert tab.resolved_backend_path() == str(rspcli)
    tab.deleteLater()


def test_resolved_backend_path_falls_back_to_detection(app, tmp_path, monkeypatch):
    """配置里的旧路径失效后，界面显示的应该是自动探测到的那一个。"""
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name, [])
    )
    rspcli = tmp_path / "rspcli.exe"
    rspcli.write_bytes(b"MZ")
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (str(rspcli),))
    for env_var in detect.PROGRAM_FILES_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    tab = ClientTab(Config(backend="hhd", backend_path=r"C:\gone\rspcli.exe"))

    assert tab.resolved_backend_path() == str(rspcli)
    tab.deleteLater()
