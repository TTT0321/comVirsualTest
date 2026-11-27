"""许可文本的定位：开发时在仓库根目录，打包后在 exe 旁边。

LGPL 合规要求随包附许可全文，所以「找得到」这件事本身是行为，
不能靠人肉记得拷贝。
"""

from __future__ import annotations

import sys

import pytest

from remote_serial_tool import licensing


def test_the_lgpl_full_text_ships_with_the_repository():
    path = licensing.license_path("LGPL-3.0.txt")

    assert path.is_file(), f"缺少 LGPL 全文：{path}"
    text = path.read_text(encoding="utf-8")
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in text
    assert "Version 3, 29 June 2007" in text


def test_the_gpl_full_text_ships_with_the_repository():
    """LGPL-3.0 第 4(b) 条要求同时附 GPL-3.0 全文，不能只放 LGPL。"""
    path = licensing.license_path("GPL-3.0.txt")

    assert path.is_file(), f"缺少 GPL 全文：{path}"
    assert "GNU GENERAL PUBLIC LICENSE" in path.read_text(encoding="utf-8")


def test_licenses_live_next_to_the_executable_when_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "remote_serial_tool.exe"))

    assert licensing.licenses_dir() == tmp_path / "LICENSES"


def test_licenses_fall_back_to_the_repository_root_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert licensing.licenses_dir() == licensing.REPOSITORY_ROOT / "LICENSES"


def test_a_missing_license_file_explains_where_it_should_be(monkeypatch, tmp_path):
    monkeypatch.setattr(licensing, "licenses_dir", lambda: tmp_path)

    with pytest.raises(FileNotFoundError) as error:
        licensing.license_text("LGPL-3.0.txt")

    assert "LGPL-3.0.txt" in str(error.value)
