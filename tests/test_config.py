"""配置持久化：JSON 存取、缺省值补齐、损坏文件不致命。"""

import json
from pathlib import Path

import remote_serial_tool
from remote_serial_tool.config import Config, default_config_path


def test_missing_file_yields_defaults(tmp_path):
    cfg = Config.load(tmp_path / "config.json")

    assert cfg.listen_port == 8888
    assert cfg.max_log_lines == 50000


def test_save_then_load_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    saved = Config(
        serial_port="COM3",
        baudrate=9600,
        bytesize=7,
        parity="E",
        stopbits=2,
        listen_port=9999,
        remote_host="10.0.0.5",
        remote_port=7777,
        max_log_lines=1000,
        backend="com0com",
        backend_path=r"C:\com0com\setupc.exe",
    )

    saved.save(path)

    assert Config.load(path) == saved


def test_saved_file_is_readable_json_object(tmp_path):
    path = tmp_path / "config.json"

    Config(listen_port=9999, max_log_lines=1000).save(path)

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["listen_port"] == 9999
    assert data["max_log_lines"] == 1000


def test_load_fills_missing_keys_with_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"baudrate": 57600}', encoding="utf-8")

    cfg = Config.load(path)

    assert cfg.baudrate == 57600
    assert cfg.listen_port == 8888
    assert cfg.max_log_lines == 50000


def test_load_ignores_unknown_keys(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"listen_port": 9100, "future_key": 1}', encoding="utf-8")

    cfg = Config.load(path)

    assert cfg.listen_port == 9100


def test_load_survives_corrupt_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ not json", encoding="utf-8")

    assert Config.load(path) == Config()


def test_save_creates_parent_directory(tmp_path):
    path = tmp_path / "nested" / "dir" / "config.json"

    Config().save(path)

    assert path.is_file()


def test_save_reports_failure_instead_of_raising(tmp_path):
    unwritable = tmp_path / "blocked"
    unwritable.mkdir()
    (unwritable / "config.json").mkdir()  # 目标是目录，写入必然失败

    assert Config().save(unwritable / "config.json") is False


def test_default_path_honours_env_override(monkeypatch, tmp_path):
    override = tmp_path / "custom.json"
    monkeypatch.setenv("REMOTE_SERIAL_TOOL_CONFIG", str(override))

    assert default_config_path() == override


def test_default_path_sits_next_to_the_application():
    expected = Path(remote_serial_tool.__file__).resolve().parent.parent / "config.json"

    assert default_config_path() == expected
