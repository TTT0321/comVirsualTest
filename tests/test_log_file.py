"""保存流量日志到文件（spec 用户故事 21）：文件必须可用。"""

from __future__ import annotations

from datetime import datetime

import pytest

from remote_serial_tool.core.logfile import default_log_name, write_log


def test_the_written_file_contains_the_lines(tmp_path):
    path = tmp_path / "log.txt"

    written = write_log(path, "[12:00:01.234] 串口→TCP  41 54")

    assert written == path
    assert path.read_text(encoding="utf-8") == "[12:00:01.234] 串口→TCP  41 54\n"


def test_the_file_is_utf8_so_chinese_survives(tmp_path):
    path = tmp_path / "log.txt"

    write_log(path, "串口→TCP  AA 55")

    assert "串口→TCP" in path.read_text(encoding="utf-8")


def test_the_trailing_newline_is_added_exactly_once(tmp_path):
    path = tmp_path / "log.txt"

    write_log(path, "one\ntwo")

    assert path.read_text(encoding="utf-8") == "one\ntwo\n"


def test_an_empty_log_writes_an_empty_file(tmp_path):
    """「没抓到流量」与「抓到一行空行」不该看起来一样。"""
    path = tmp_path / "log.txt"

    write_log(path, "")

    assert path.read_text(encoding="utf-8") == ""


def test_saving_overwrites_rather_than_appending(tmp_path):
    path = tmp_path / "log.txt"
    write_log(path, "first")

    write_log(path, "second")

    assert path.read_text(encoding="utf-8") == "second\n"


def test_a_bad_path_raises_instead_of_failing_silently(tmp_path):
    with pytest.raises(OSError):
        write_log(tmp_path / "no-such-dir" / "log.txt", "x")


def test_the_default_name_says_what_it_is_and_is_a_txt_file():
    name = default_log_name(datetime(2026, 11, 28, 10, 45, 0))

    assert name.startswith("流量日志-")
    assert name.endswith(".txt")
    assert "20261128" in name
