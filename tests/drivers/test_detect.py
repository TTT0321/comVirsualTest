"""后端探测：找 setupc / rspcli、按名字构造后端。

探测会读环境变量与真实安装目录，测试必须先把这些外部输入清干净，
否则本机真装了 HHD 就会污染「没装」的断言。
"""

from __future__ import annotations

import pytest

from remote_serial_tool.drivers import detect
from remote_serial_tool.drivers.com0com import Com0comBackend
from remote_serial_tool.drivers.hhd import HhdBackend


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """断开所有外部输入：环境变量与真实安装目录。"""
    monkeypatch.delenv(detect.SETUPC_ENV_VAR, raising=False)
    monkeypatch.delenv(detect.RSPCLI_ENV_VAR, raising=False)
    for env_var in detect.PROGRAM_FILES_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", ())
    monkeypatch.setattr(detect, "HHD_CANDIDATES", ())


@pytest.fixture
def setupc(tmp_path) -> str:
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    return str(path)


@pytest.fixture
def rspcli(tmp_path) -> str:
    path = tmp_path / "rspcli.exe"
    path.write_bytes(b"MZ")
    return str(path)


# ---- com0com ----

def test_explicit_path_wins(setupc):
    assert detect.find_setupc(setupc) == setupc


def test_env_var_is_used_when_no_explicit_path(setupc, monkeypatch):
    monkeypatch.setenv(detect.SETUPC_ENV_VAR, setupc)

    assert detect.find_setupc("") == setupc


def test_common_install_location_is_probed(tmp_path, monkeypatch):
    path = tmp_path / "setupc.exe"
    path.write_bytes(b"MZ")
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (str(path),))

    assert detect.find_setupc("") == str(path)


def test_nothing_found_yields_an_empty_path(tmp_path, monkeypatch):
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


def test_install_hint_mentions_the_env_var():
    assert detect.SETUPC_ENV_VAR in detect.describe_install_hint("com0com")


# ---- HHD ----

def test_find_rspcli_prefers_the_explicit_path(rspcli):
    assert detect.find_rspcli(rspcli) == rspcli


def test_find_rspcli_uses_the_env_var_when_no_explicit_path(rspcli, monkeypatch):
    monkeypatch.setenv(detect.RSPCLI_ENV_VAR, rspcli)

    assert detect.find_rspcli("") == rspcli


def test_find_rspcli_probes_the_standard_program_files_location(tmp_path, monkeypatch):
    path = tmp_path / "rspcli.exe"
    path.write_bytes(b"MZ")
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (str(path),))

    assert detect.find_rspcli("") == str(path)


def test_find_rspcli_builds_the_candidate_from_program_files(monkeypatch):
    """默认候选里必须有 %ProgramFiles% 下 HHD 的官方落点。"""
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")

    candidates = detect.hhd_candidates()

    assert (
        r"C:\Program Files\HHD Software\Virtual Serial Port Tools\rspcli.exe"
        in candidates
    )


def test_find_rspcli_falls_back_to_the_32_bit_program_files(monkeypatch):
    monkeypatch.setenv("ProgramFiles(x86)", r"C:\Program Files (x86)")

    candidates = detect.hhd_candidates()

    assert any("Program Files (x86)" in candidate for candidate in candidates)


def test_hhd_candidates_never_repeat_the_same_path(monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    monkeypatch.setenv("ProgramW6432", r"C:\Program Files")
    monkeypatch.setattr(
        detect,
        "HHD_CANDIDATES",
        (r"C:\Program Files\HHD Software\Virtual Serial Port Tools\rspcli.exe",),
    )

    candidates = detect.hhd_candidates()

    assert len(candidates) == 1


def test_find_rspcli_returns_an_empty_path_when_nothing_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (str(tmp_path / "nope.exe"),))

    assert detect.find_rspcli("") == ""


def test_find_rspcli_ignores_an_invalid_explicit_path(rspcli, monkeypatch):
    monkeypatch.setenv(detect.RSPCLI_ENV_VAR, rspcli)

    assert detect.find_rspcli(r"C:\nowhere\rspcli.exe") == rspcli


def test_make_backend_builds_an_hhd_backend(rspcli):
    backend = detect.make_backend("hhd", rspcli)

    assert isinstance(backend, HhdBackend)
    assert backend.rspcli_path == rspcli


def test_make_backend_no_longer_rejects_hhd():
    backend = detect.make_backend("hhd")

    assert backend.name == "hhd"
    assert backend.is_secure_boot_safe() is True


def test_make_backend_falls_back_to_detection_for_a_stale_path(rspcli, monkeypatch):
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (rspcli,))

    backend = detect.make_backend("hhd", r"C:\nowhere\rspcli.exe")

    assert backend.rspcli_path == rspcli


def test_hhd_install_hint_mentions_the_env_var():
    hint = detect.describe_install_hint("hhd")

    assert detect.RSPCLI_ENV_VAR in hint
    assert "HHD" in hint


# ---- 可用后端与默认选择 ----

def test_available_backends_is_empty_without_an_install():
    assert detect.available_backends() == []


def test_available_backends_lists_an_installed_com0com(setupc, monkeypatch):
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (setupc,))

    backends = detect.available_backends()

    assert [backend.name for backend in backends] == ["com0com"]


def test_available_backends_lists_an_installed_hhd(rspcli, monkeypatch):
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (rspcli,))

    backends = detect.available_backends()

    assert [backend.name for backend in backends] == ["hhd"]


def test_available_backends_prefers_hhd_over_com0com(setupc, rspcli, monkeypatch):
    """HHD 是交付后端，com0com 只是开发期兜底，所以 HHD 排前面。"""
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (rspcli,))
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (setupc,))

    names = [backend.name for backend in detect.available_backends()]

    assert names == ["hhd", "com0com"]


def test_default_backend_is_hhd_when_it_is_installed(rspcli, monkeypatch):
    monkeypatch.setattr(detect, "HHD_CANDIDATES", (rspcli,))

    assert detect.default_backend_name() == "hhd"


def test_default_backend_falls_back_to_com0com(setupc, monkeypatch):
    monkeypatch.setattr(detect, "COM0COM_CANDIDATES", (setupc,))

    assert detect.default_backend_name() == "com0com"


def test_default_backend_is_hhd_when_nothing_is_installed():
    assert detect.default_backend_name() == "hhd"


def test_backend_names_are_the_supported_set():
    assert detect.BACKEND_NAMES == ("hhd", "com0com")
