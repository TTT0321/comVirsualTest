"""后端探测：找 setupc、按名字构造后端。"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers import detect
from remote_serial_tool.drivers.com0com import Com0comBackend


@pytest.fixture
def setupc(tmp_path, monkeypatch) -> str:
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    # 清掉环境变量与常见路径的干扰，让测试只依赖显式参数
    monkeypatch.delenv(detect.SETUPC_ENV_VAR, raising=False)
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", ())
    return str(path)


def test_explicit_path_wins(setupc):
    assert detect.find_setupc(setupc) == setupc


def test_env_var_is_used_when_no_explicit_path(setupc, monkeypatch):
    monkeypatch.setenv(detect.SETUPC_ENV_VAR, setupc)

    assert detect.find_setupc("") == setupc


def test_common_install_location_is_probed(tmp_path, monkeypatch):
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    monkeypatch.delenv(detect.SETUPC_ENV_VAR, raising=False)
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (str(path),))

    assert detect.find_setupc("") == str(path)


def test_nothing_found_yields_an_empty_path(tmp_path, monkeypatch):
    monkeypatch.delenv(detect.SETUPC_ENV_VAR, raising=False)
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (str(tmp_path / "nope.exe"),))

    assert detect.find_setupc("") == ""


def test_invalid_explicit_path_falls_through_to_the_search(setupc, monkeypatch):
    monkeypatch.setenv(detect.SETUPC_ENV_VAR, setupc)

    assert detect.find_setupc(r"C:\nowhere\setupc.exe") == setupc


def test_make_backend_builds_a_com0com_backend(setupc):
    backend = detect.make_backend("com0com", setupc)

    assert isinstance(backend, Com0comBackend)
    assert backend.setupc_path == setupc


def test_make_backend_rejects_unknown_names():
    with pytest.raises(ValueError):
        detect.make_backend("nonsense")


def test_available_backends_is_empty_without_an_install(tmp_path, monkeypatch):
    monkeypatch.delenv(detect.SETUPC_ENV_VAR, raising=False)
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (str(tmp_path / "nope.exe"),))

    assert detect.available_backends() == []


def test_available_backends_lists_an_installed_com0com(setupc, monkeypatch):
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (setupc,))

    backends = detect.available_backends()

    assert [backend.name for backend in backends] == ["com0com"]


def test_install_hint_mentions_the_env_var():
    assert detect.SETUPC_ENV_VAR in detect.describe_install_hint()
