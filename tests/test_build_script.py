"""打包脚本的可测部分：命令行参数与随包文件。

真正的体积与 manifest 由 `scripts/build.py` 在构建后自检（见 build_script 里的
verify 步骤），这里钉住的是「脚本会要求哪些开关」——参数写错就白打包一次。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts import build as build_script


def test_the_build_uses_onedir_windowed_and_the_expected_name():
    args = build_script.pyinstaller_args(Path("dist"), Path("build"))

    assert "--onedir" in args
    assert "--windowed" in args
    assert args[args.index("--name") + 1] == "remote_serial_tool"


def test_the_build_requests_administrator_in_the_manifest():
    args = build_script.pyinstaller_args(Path("dist"), Path("build"))

    assert "--uac-admin" in args, "没有 --uac-admin 就不会弹 UAC"


def test_the_build_prunes_the_qt_modules_the_ticket_names():
    args = build_script.pyinstaller_args(Path("dist"), Path("build"))
    excluded = {args[i + 1] for i, a in enumerate(args) if a == "--exclude-module"}

    for module in (
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.Qt3DCore",
        "PySide6.QtMultimedia",
        "PySide6.QtCharts",
    ):
        assert module in excluded, f"{module} 没被排除，产物体积会超标"


def test_the_build_never_asks_for_a_onefile_bundle():
    args = build_script.pyinstaller_args(Path("dist"), Path("build"))

    assert "--onefile" not in args


def test_the_build_targets_the_package_entry_point():
    args = build_script.pyinstaller_args(Path("dist"), Path("build"))

    entry = Path(args[-1])
    assert entry.parent.name == "remote_serial_tool"
    assert entry.name == "__main__.py"


def test_the_license_files_are_the_ones_copied_into_the_dist():
    names = [path.name for path in build_script.license_files()]

    assert "LGPL-3.0.txt" in names
    assert "GPL-3.0.txt" in names


def test_the_third_party_notice_ships_with_the_build():
    assert build_script.THIRD_PARTY_NOTICES.is_file()
    text = build_script.THIRD_PARTY_NOTICES.read_text(encoding="utf-8")
    assert "LGPL-3.0" in text
    assert "pyserial" in text.lower()
    assert "BSD" in text


def test_the_size_limit_is_one_hundred_megabytes():
    assert build_script.SIZE_LIMIT_BYTES == 100 * 1024 * 1024


def test_directory_size_sums_every_file_below_the_directory(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.bin").write_bytes(b"x" * 50)

    assert build_script.directory_size(tmp_path) == 150


def test_a_build_that_exceeds_the_limit_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(
        build_script, "directory_size", lambda path: build_script.SIZE_LIMIT_BYTES + 1
    )

    with pytest.raises(build_script.BuildError) as error:
        build_script.check_size(tmp_path)

    assert "100" in str(error.value)


def test_a_build_within_the_limit_passes(monkeypatch, tmp_path):
    monkeypatch.setattr(build_script, "directory_size", lambda path: 1024)

    build_script.check_size(tmp_path)  # 不抛异常即通过


def test_prune_works_on_the_pyinstaller_6_internal_layout(tmp_path):
    """PyInstaller 6.x 把运行时放进 _internal/，裁剪必须跟进去，否则等于没裁。"""
    internal = tmp_path / "_internal" / "PySide6"
    internal.mkdir(parents=True)
    (internal / "opengl32sw.dll").write_bytes(b"x" * 100)
    (internal / "Qt6Core.dll").write_bytes(b"x" * 100)
    (internal / "QtCore.pyi").write_text("stub", encoding="utf-8")

    build_script.prune(tmp_path)

    assert not (internal / "opengl32sw.dll").exists(), "软件 OpenGL 回退没被删掉"
    assert not (internal / "QtCore.pyi").exists(), "类型存根没被删掉"
    assert (internal / "Qt6Core.dll").exists(), "裁剪误删了必需的 Qt6Core"


def test_runtime_root_follows_the_internal_subdirectory(tmp_path):
    internal = tmp_path / "_internal"
    internal.mkdir()

    assert build_script.runtime_root(tmp_path) == internal


def test_runtime_root_falls_back_to_the_target_directory(tmp_path):
    assert build_script.runtime_root(tmp_path) == tmp_path


@pytest.mark.skipif(sys.platform != "win32", reason="manifest 只在 Windows PE 上有")
def test_the_manifest_reader_finds_the_requested_execution_level(tmp_path):
    manifest = tmp_path / "app.manifest"
    manifest.write_text(
        "<assembly><trustInfo><security><requestedPrivileges>"
        '<requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>'
        "</requestedPrivileges></security></trustInfo></assembly>",
        encoding="utf-8",
    )

    assert build_script.manifest_requests_admin(manifest.read_bytes())
    assert not build_script.manifest_requests_admin(b"<assembly></assembly>")


# ---- 运行时完整性 ----


def make_runtime(tmp_path, *, files: int = 60) -> Path:
    """造一个假的 _internal 目录，含必需文件。"""
    internal = tmp_path / "_internal"
    internal.mkdir(parents=True)
    for name in (
        "base_library.zip",
        "python312.dll",
        "python3.dll",
        "VCRUNTIME140.dll",
        "_socket.pyd",
        "_ctypes.pyd",
    ):
        (internal / name).write_bytes(b"x")
    for index in range(max(0, files - 6)):
        (internal / f"extra{index}.dll").write_bytes(b"x")
    return internal


def test_a_complete_runtime_passes(tmp_path):
    make_runtime(tmp_path)

    build_script.verify_runtime_is_complete(tmp_path)  # 不抛异常即通过


def test_a_missing_base_library_is_rejected(tmp_path):
    """base_library.zip 里是标准库，缺了连 encodings 都导不进来。

    曾经出现过 PyInstaller 退出码 0、体积 65MB 过关、但产物只有 24 个文件
    的情况——双击就是 `No module named 'encodings'`。
    """
    internal = make_runtime(tmp_path)
    (internal / "base_library.zip").unlink()

    with pytest.raises(build_script.BuildError) as error:
        build_script.verify_runtime_is_complete(tmp_path)

    assert "base_library.zip" in str(error.value)


def test_a_truncated_runtime_is_rejected(tmp_path):
    """文件数明显偏少 = 构建中途失败，不能因为体积达标就放行。"""
    internal = tmp_path / "_internal"
    internal.mkdir(parents=True)
    for name in (
        "base_library.zip",
        "python312.dll",
        "python3.dll",
        "VCRUNTIME140.dll",
        "_socket.pyd",
        "_ctypes.pyd",
    ):
        (internal / name).write_bytes(b"x")

    with pytest.raises(build_script.BuildError) as error:
        build_script.verify_runtime_is_complete(tmp_path)

    assert "少于预期" in str(error.value)
