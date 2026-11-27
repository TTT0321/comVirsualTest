"""后端自动检测（spec 用户故事 8）：默认选已安装的，未安装的标出来。

`available_backends()` / `default_backend_name()` 此前只有测试调用，本票
把它们接进界面。这里钉住两个层面：探测函数本身，以及界面确实用了它们。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from remote_serial_tool.config import Config
from remote_serial_tool.drivers import detect
from remote_serial_tool.drivers.base import VirtualPort, VirtualPortBackend
from remote_serial_tool.ui import client_tab
from remote_serial_tool.ui.client_tab import UNAVAILABLE_SUFFIX, ClientTab


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """清掉环境变量与静态候选，免得本机真装了驱动就污染断言。"""
    for env_var in (
        detect.SETUPC_ENV_VAR,
        detect.RSPCLI_ENV_VAR,
        *detect.PROGRAM_FILES_ENV_VARS,
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setattr(detect, "HHD_CANDIDATES", ())
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", ())


class StubBackend(VirtualPortBackend):
    def __init__(self, name: str) -> None:
        self.name = name

    def probe(self) -> bool:
        return True

    def list_ports(self) -> list[VirtualPort]:
        return []

    def create(self, com_number: int | None = None) -> VirtualPort:
        return VirtualPort(com_name="COM5", peer="COM6", backend_name=self.name)

    def delete(self, port: VirtualPort) -> None:
        return None

    def is_secure_boot_safe(self) -> bool:
        return self.name == "hhd"


def _install(monkeypatch, tmp_path, name: str) -> None:
    exe = tmp_path / ("rspcli.exe" if name == "hhd" else "setupc.exe")
    exe.write_bytes(b"MZ")
    if name == "hhd":
        monkeypatch.setattr(detect, "HHD_CANDIDATES", (str(exe),))
    else:
        monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (str(exe),))


# ---- 探测函数 ----


def test_nothing_installed_yields_no_backends():
    assert detect.available_backends() == []
    assert detect.installed_backend_names() == set()


def test_hhd_is_detected_when_installed(monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path, "hhd")

    assert detect.installed_backend_names() == {"hhd"}
    assert detect.default_backend_name() == "hhd"


def test_com0com_is_the_default_when_it_is_all_that_is_installed(monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path, "com0com")

    assert detect.installed_backend_names() == {"com0com"}
    assert detect.default_backend_name() == "com0com"


def test_hhd_wins_when_both_are_installed(monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path, "hhd")
    _install(monkeypatch, tmp_path, "com0com")

    assert detect.default_backend_name() == "hhd"


def test_the_default_falls_back_to_hhd_when_nothing_is_installed():
    """没装任何后端时也要给一个合法名字，界面不能拿到空值。"""
    assert detect.default_backend_name() == "hhd"


# ---- 界面接线 ----


def test_uninstalled_backends_are_marked_in_the_dropdown(app, monkeypatch):
    """没装的后端带后缀，用户一眼看出选了也会失败。

    这里不注入 `backend=`——注入会跳过探测（自检脚本正依赖这一点），
    只有走生产路径才测得到标注。
    """
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name)
    )
    tab = ClientTab(Config())

    labels = [tab.backend_combo.itemText(i) for i in range(tab.backend_combo.count())]
    assert all(label.endswith(UNAVAILABLE_SUFFIX) for label in labels), labels
    tab.deleteLater()


def test_installed_backends_are_not_marked(app, monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path, "hhd")
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name)
    )
    tab = ClientTab(Config())

    labels = [tab.backend_combo.itemText(i) for i in range(tab.backend_combo.count())]
    assert labels[0] == "HHD", labels
    assert labels[1].endswith(UNAVAILABLE_SUFFIX), labels
    tab.deleteLater()


def test_the_configured_backend_is_still_preferred(app, monkeypatch, tmp_path):
    """用户上次的选择优先，哪怕另一个后端也装着。"""
    _install(monkeypatch, tmp_path, "hhd")
    _install(monkeypatch, tmp_path, "com0com")
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name)
    )
    tab = ClientTab(Config(backend="com0com"))

    assert tab.backend_combo.currentData() == "com0com"
    tab.deleteLater()


def test_an_unknown_configured_backend_falls_back_to_the_detected_one(
    app, monkeypatch, tmp_path
):
    _install(monkeypatch, tmp_path, "com0com")
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name)
    )
    tab = ClientTab(Config(backend="nonsense"))

    assert tab.backend_combo.currentData() == "com0com"
    tab.deleteLater()


def test_a_successful_probe_clears_the_unavailable_mark(app, monkeypatch):
    monkeypatch.setattr(
        client_tab, "make_backend", lambda name, path="", **kw: StubBackend(name)
    )
    tab = ClientTab(Config())

    tab._on_probe()

    labels = [tab.backend_combo.itemText(i) for i in range(tab.backend_combo.count())]
    assert "HHD" in labels, labels
    tab.deleteLater()
