"""PyInstaller 打包入口：产物、许可文件、体积与提权自检。

用法（非交互，可直接进 CI）：

    python -m uv run python scripts/build.py
    python -m uv run python scripts/build.py --skip-build   # 只重跑自检
    python -m uv run python scripts/build.py --clean        # 先清 build 缓存

产物：`dist/remote_serial_tool/remote_serial_tool.exe` 及同目录的
`LICENSES/`、`THIRD-PARTY-NOTICES.md`。整个目录拷到未装 Python 的机器即可运行。

自检三件事，任一不过就以非零码退出：
  1. 目录体积 < 100MB
  2. exe 的内嵌 manifest 声明 requireAdministrator（启动弹一次 UAC）
  3. LICENSES/LGPL-3.0.txt 与 LICENSES/GPL-3.0.txt 在位
"""

from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
if str(REPOSITORY_ROOT) not in sys.path:
    # 允许直接 `python scripts/build.py`（不经 -m），此时仓库根不在 sys.path
    sys.path.insert(0, str(REPOSITORY_ROOT))

from remote_serial_tool import licensing  # noqa: E402

APP_NAME = "remote_serial_tool"
ENTRY_SCRIPT = REPOSITORY_ROOT / APP_NAME / "__main__.py"
DIST_DIR = REPOSITORY_ROOT / "dist"
BUILD_DIR = REPOSITORY_ROOT / "build"
TARGET_DIR = DIST_DIR / APP_NAME
EXE_PATH = TARGET_DIR / f"{APP_NAME}.exe"
THIRD_PARTY_NOTICES = REPOSITORY_ROOT / "THIRD-PARTY-NOTICES.md"

SIZE_LIMIT_BYTES = 100 * 1024 * 1024
MEGABYTE = 1024 * 1024

# 完整构建的 `_internal/` 里约 47 个顶层文件（不含 PySide6 子目录）。
# 取 35 作下限：够宽松，不至于因 PyInstaller 版本差异误报，又能挡住
# 「只拷了二十几个文件」那种残缺产物。
MIN_RUNTIME_FILES = 35

# 体积关键。未裁剪的 PySide6 达 200–800MB；这里排除本工具从不 import 的模块。
# 前五项是 issue #9 点名的，其余是同理的 Qt 子系统（QML/Quick、SQL、多媒体、
# 3D、WebEngine、打印、Designer 等），widgets 应用一个都用不到。
EXCLUDED_MODULES = (
    "tkinter",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtHelp",
    "PySide6.QtXml",
    "PySide6.QtDBus",
    "PySide6.QtPrintSupport",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtConcurrent",
    "PySide6.QtLabsStyleKit",
)

# 运行时不 import、但 PyInstaller 会凭 hook 收进来的 Qt 插件与 DLL。
# 路径相对 `_internal/`（PyInstaller 6.x 把运行时都放在这个子目录里）。
# 只删确定用不到的：保留 platforms / styles / imageformats / iconengines，
# 少了它们窗口根本起不来。
PRUNED_PATTERNS = (
    # 软件 OpenGL 回退，19.7MB。纯 widgets 应用走 raster 绘制引擎，用不到它。
    # 计划文档 5.2 明确点了这一条可删。
    "PySide6/opengl32sw.dll",
    "PySide6/d3dcompiler_47.dll",
    # 本工具用 Python 的 socket，不用 Qt 的网络栈——但 Qt6Network.dll 要留着：
    # plugins/generic/qtuiotouchplugin.dll 依赖它，删掉会让插件加载时报错。
    "PySide6/plugins/tls",
    "PySide6/plugins/networkinformation",
    # 不用 SVG 渲染
    "PySide6/Qt6Svg.dll",
    "PySide6/plugins/imageformats/qsvg.dll",
    "PySide6/plugins/iconengines/qsvgicon.dll",
    # 不写数据库、不跑 QML/Quick、不用打印、Designer、Help
    "PySide6/Qt6Sql.dll",
    "PySide6/plugins/sqldrivers",
    "PySide6/Qt6Qml*.dll",
    "PySide6/Qt6Quick*.dll",
    "PySide6/Qt6Labs*.dll",
    "PySide6/Qt6Test.dll",
    "PySide6/Qt6Designer*.dll",
    "PySide6/Qt6UiTools.dll",
    "PySide6/Qt6Help.dll",
    "PySide6/Qt6OpenGL*.dll",
    "PySide6/Qt6PrintSupport.dll",
    "PySide6/Qt6Xml.dll",
    "PySide6/Qt6DBus.dll",
    "PySide6/Qt6Concurrent.dll",
    "PySide6/Qt6Charts*.dll",
    "PySide6/Qt6Multimedia*.dll",
    "PySide6/Qt6Pdf*.dll",
    "PySide6/Qt6WebEngine*.dll",
    "PySide6/plugins/multimedia",
    "PySide6/plugins/printsupport",
    "PySide6/plugins/designer",
    "PySide6/plugins/qmltooling",
    # 打包时带进来的构建期资源，运行时用不到
    "PySide6/translations",
    "PySide6/qml",
    "PySide6/typesystems",
    "PySide6/include",
    "PySide6/glue",
    "PySide6/doc",
    "PySide6/support",
    "PySide6/scripts",
)

# PyInstaller 会为每个 Qt 模块写一份 .pyi 类型存根，运行时毫无用处
PRUNED_SUFFIXES = (".pyi", ".abi3.lib", ".lib")


class BuildError(RuntimeError):
    """自检失败。带明确原因，避免只看退出码猜。"""


def pyinstaller_args(dist_dir: Path, build_dir: Path) -> list[str]:
    """PyInstaller 命令行。

    `--uac-admin` 让 PyInstaller 生成带 `requireAdministrator` 的 manifest。
    它与 `--windowed` 不冲突：manifest 的生成与 console/windowed 选择互不影响，
    后者只决定链接哪个 bootloader。窗口模式 + 提权正是本工具要的组合——
    提权只发生在启动时一次，之后创建虚拟串口不再弹 UAC。
    """
    args = [
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--uac-admin",
        "--name",
        APP_NAME,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--log-level",
        "WARN",
        "--hidden-import",
        "serial.tools.list_ports_windows",
    ]
    for module in EXCLUDED_MODULES:
        args += ["--exclude-module", module]
    args.append(str(ENTRY_SCRIPT))
    return args


def license_files() -> list[Path]:
    """要拷进产物目录的许可全文。"""
    return [licensing.license_path(name) for name in licensing.BUNDLED_LICENSES]


def directory_size(path: Path) -> int:
    """目录下所有普通文件的字节数之和。"""
    total = 0
    for entry in Path(path).rglob("*"):
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except OSError:
            continue
    return total


def check_size(path: Path, *, limit: int = SIZE_LIMIT_BYTES) -> int:
    """体积必须小于 limit。返回实测字节数。"""
    size = directory_size(path)
    if size >= limit:
        raise BuildError(
            f"产物体积 {size / MEGABYTE:.1f}MB 超过 {limit / MEGABYTE:.0f}MB 上限。"
            "请往 EXCLUDED_MODULES / PRUNED_PATTERNS 里补排除项。"
        )
    return size


def manifest_requests_admin(manifest: bytes) -> bool:
    """manifest 文本是否声明了 requireAdministrator。"""
    return b"requireAdministrator" in manifest


def read_embedded_manifest(exe_path: Path) -> bytes:
    """从 PE 的 RT_MANIFEST 资源里取出内嵌 manifest。

    直接读资源而不是在 exe 里全文搜 `<assembly`——后者会命中 PyInstaller
    自己的字符串，证明不了 Windows 真的会读这份 manifest。
    """
    import pefile

    RT_MANIFEST = 24
    pe = pefile.PE(str(exe_path), fast_load=True)
    try:
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        for entry in getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None).entries:
            if entry.id != RT_MANIFEST:
                continue
            for name_entry in entry.directory.entries:
                for lang_entry in name_entry.directory.entries:
                    data_rva = lang_entry.data.struct.OffsetToData
                    size = lang_entry.data.struct.Size
                    return pe.get_memory_mapped_image()[data_rva : data_rva + size]
        raise BuildError(f"{exe_path.name} 里找不到 RT_MANIFEST 资源")
    finally:
        pe.close()


def verify_manifest(exe_path: Path) -> bytes:
    """确认 exe 请求管理员权限，返回 manifest 原文供调用方打印证据。"""
    if not exe_path.is_file():
        raise BuildError(f"找不到可执行文件：{exe_path}")
    manifest = read_embedded_manifest(exe_path)
    if not manifest_requests_admin(manifest):
        raise BuildError(
            f"{exe_path.name} 的 manifest 没有 requireAdministrator，"
            "启动不会弹 UAC。检查 --uac-admin 是否还在命令行里。"
        )
    return manifest


def copy_licenses(target_dir: Path) -> list[Path]:
    """把许可全文与第三方声明拷进产物目录。"""
    licenses_target = target_dir / "LICENSES"
    licenses_target.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for source in license_files():
        if not source.is_file():
            raise BuildError(f"缺少许可全文：{source}")
        destination = licenses_target / source.name
        shutil.copy2(source, destination)
        copied.append(destination)
    if not THIRD_PARTY_NOTICES.is_file():
        raise BuildError(f"缺少第三方声明：{THIRD_PARTY_NOTICES}")
    destination = target_dir / THIRD_PARTY_NOTICES.name
    shutil.copy2(THIRD_PARTY_NOTICES, destination)
    copied.append(destination)
    return copied


def runtime_root(target_dir: Path) -> Path:
    """运行时文件所在目录。

    PyInstaller 6.x 把 DLL/插件放进 `_internal/`，exe 与 LICENSES 在它外面；
    6.0 之前是平铺的。两种布局都支持，避免升级 PyInstaller 就悄悄不裁剪。
    """
    internal = target_dir / "_internal"
    return internal if internal.is_dir() else target_dir


def prune(target_dir: Path) -> int:
    """删掉 PRUNED_PATTERNS / PRUNED_SUFFIXES 命中的文件与目录。返回删除的文件数。"""
    root = runtime_root(target_dir)
    removed = 0
    for pattern in PRUNED_PATTERNS:
        for match in root.glob(pattern):
            if match.is_dir():
                removed += sum(1 for item in match.rglob("*") if item.is_file())
                shutil.rmtree(match, ignore_errors=True)
            elif match.is_file():
                match.unlink(missing_ok=True)
                removed += 1
    for suffix in PRUNED_SUFFIXES:
        for match in root.rglob(f"*{suffix}"):
            if match.is_file():
                match.unlink(missing_ok=True)
                removed += 1
    return removed


def run_pyinstaller(*, clean: bool = False) -> None:
    """调用 PyInstaller。用当前解释器 -m，保证用的是 uv 环境里的那份。"""
    if clean:
        shutil.rmtree(BUILD_DIR, ignore_errors=True)
    if TARGET_DIR.exists():
        shutil.rmtree(TARGET_DIR, ignore_errors=True)
    command = [sys.executable, "-m", "PyInstaller", *pyinstaller_args(DIST_DIR, BUILD_DIR)]
    print("[build] " + " ".join(command[:8]) + " ...", flush=True)
    completed = subprocess.run(command, cwd=REPOSITORY_ROOT, check=False)
    if completed.returncode != 0:
        raise BuildError(f"PyInstaller 退出码 {completed.returncode}")


def report(*, size: int, manifest: bytes, copied: list[Path]) -> None:
    """把自检结果打到 stdout，作为可留存的证据。"""
    print("")
    print("=" * 62)
    print(f"产物目录 : {TARGET_DIR}")
    print(f"可执行   : {EXE_PATH}")
    print(f"体积     : {size} 字节 = {size / MEGABYTE:.2f} MB（上限 100 MB）")
    print(f"许可文件 : {', '.join(path.name for path in copied)}")
    print("-" * 62)
    print("内嵌 manifest：")
    print(manifest.decode("utf-8", errors="replace"))
    print("=" * 62)


def _configure_stdout() -> None:
    """让中文报告在 GBK 控制台也不炸、不乱码。

    Windows 控制台默认 GBK，直接 print 中文报告会在某些环境下抛
    UnicodeEncodeError 或显示成乱码。这里尽量切 UTF-8，切不动就降级成
    「不可编码字符替换掉」——报告宁可缺字，也不能让构建因打印失败而失败。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def verify_no_broken_qt_imports(target_dir: Path) -> None:
    """确认没有 Qt DLL 被删掉之后还被人依赖。

    体积靠删文件换来的，删错一个就是启动即崩。这里遍历所有 DLL/PYD 的导入表，
    检查每个 Qt6*/PySide6* 依赖是否仍然存在——比「双击试试」更早、更确定。
    """
    import pefile

    root = runtime_root(target_dir)
    available = {path.name.lower() for path in root.rglob("*") if path.is_file()}
    missing: list[str] = []
    for binary in list(root.rglob("*.dll")) + list(root.rglob("*.pyd")):
        try:
            pe = pefile.PE(str(binary), fast_load=True)
            pe.parse_data_directories(
                directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
            )
            imports = [
                entry.dll.decode()
                for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])
            ]
            pe.close()
        except pefile.PEFormatError:
            continue
        for dependency in imports:
            lowered = dependency.lower()
            if not (lowered.startswith("qt6") or "pyside" in lowered):
                continue
            if lowered not in available:
                missing.append(f"{binary.name} 需要 {dependency}，但它已被裁剪掉")
    if missing:
        raise BuildError("裁剪破坏了依赖关系：\n  " + "\n  ".join(sorted(set(missing))))


def verify_runtime_is_complete(target_dir: Path) -> None:
    """确认产物里 Python 运行时真的齐全。

    这一条是补出来的：曾经出现过 PyInstaller 退出码 0、体积也过关（65MB），
    但 `_internal/` 里只有 24 个文件、连 `base_library.zip` 都没有的情况。
    双击就是 `Fatal Python error: init_fs_encoding ... No module named
    'encodings'`——体积检查完全看不出这种残缺。

    缺 `base_library.zip` 尤其致命：Python 标准库全在里面，包括启动时第一个
    要用的 `encodings`。
    """
    root = runtime_root(target_dir)

    required = (
        "base_library.zip",     # 标准库，缺了连 encodings 都导不进来
        "python312.dll",        # 解释器本体（版本升级时这里要跟着改）
        "python3.dll",
        "VCRUNTIME140.dll",
        "_socket.pyd",
        "_ctypes.pyd",
    )
    missing = [name for name in required if not (root / name).is_file()]
    if missing:
        raise BuildError(
            "产物缺少 Python 运行时文件：\n  "
            + "\n  ".join(missing)
            + "\n这通常是 PyInstaller 中途失败但退出码仍为 0。"
            "请加 --clean 重新打包。"
        )

    # 文件总数做下限校验：完整构建约 47 个顶层运行时文件，残缺时只有二十几个。
    # 用下限而不是精确值，免得 PyInstaller 版本变化导致误报。
    total = sum(1 for path in root.rglob("*") if path.is_file())
    if total < MIN_RUNTIME_FILES:
        raise BuildError(
            f"产物只有 {total} 个文件，少于预期的 {MIN_RUNTIME_FILES} 个。"
            "这通常是 PyInstaller 中途失败但退出码仍为 0，请加 --clean 重新打包。"
        )


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = argparse.ArgumentParser(description="打包 remote_serial_tool 并自检")
    parser.add_argument("--skip-build", action="store_true", help="跳过 PyInstaller，只重跑自检")
    parser.add_argument("--clean", action="store_true", help="先删 build 缓存再打包")
    options = parser.parse_args(argv)

    try:
        if not options.skip_build:
            run_pyinstaller(clean=options.clean)
            prune(TARGET_DIR)
        verify_runtime_is_complete(TARGET_DIR)
        verify_no_broken_qt_imports(TARGET_DIR)
        copied = copy_licenses(TARGET_DIR)
        manifest = verify_manifest(EXE_PATH)
        size = check_size(TARGET_DIR)
    except BuildError as error:
        print(f"[build] 失败：{error}", file=sys.stderr)
        return 1

    report(size=size, manifest=manifest, copied=copied)
    print(f"[build] 通过。把整个 {TARGET_DIR} 目录拷到目标机器即可运行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
