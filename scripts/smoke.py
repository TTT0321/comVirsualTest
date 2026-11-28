"""驱动层真机自检：建、列、删、孤儿检测。

这些检查需要真实的驱动与管理员权限，跑不进 pytest，所以单独成脚本。
以往这类验证都是一次性脚本，用完就删，下次要重写一遍——现在固定在这里。

用法：

    python -m uv run python scripts/smoke.py list
    python -m uv run python scripts/smoke.py roundtrip 140
    python -m uv run python scripts/smoke.py orphans
    python -m uv run python scripts/smoke.py all

`roundtrip` 会真的创建并删除一对端口，需要管理员权限。它自带清理：
无论成功失败都尝试删掉自己建的端口对，不留垃圾。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from remote_serial_tool.admin import is_admin  # noqa: E402
from remote_serial_tool.drivers.base import DriverError, VirtualPort  # noqa: E402
from remote_serial_tool.drivers.detect import (  # noqa: E402
    BACKEND_NAMES,
    make_backend,
)

# 自检用的端口号段。挑高位，避免撞上用户已有的端口。
DEFAULT_NUMBER = 240

_COM = re.compile(r"COM(\d+)", re.IGNORECASE)


def show(tag: str, ok: bool, detail: str = "") -> None:
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {tag}{(' — ' + detail) if detail else ''}")


def backend_or_none(name: str):
    try:
        return make_backend(name)
    except ValueError as exc:
        show(f"{name} 构造", False, str(exc))
        return None


def cmd_list(_args) -> int:
    """两个后端各列一次，打印端口对。"""
    failed = 0
    for name in BACKEND_NAMES:
        backend = backend_or_none(name)
        if backend is None:
            failed += 1
            continue
        try:
            ports = backend.list_ports()
        except DriverError as exc:
            # 未提权时 HHD 必然走到这里，这是环境问题不是代码问题
            hint = "（需要管理员权限）" if not is_admin() else ""
            show(f"{name} 列举", False, f"{str(exc).splitlines()[0]}{hint}")
            failed += 1
            continue
        detail = ", ".join(f"{p.com_name}<->{p.peer}" for p in ports) or "（无端口对）"
        show(f"{name} 列举", True, detail)
    return 1 if failed else 0


def pnp_ports(prefix: str = "HHD") -> list[str]:
    """设备管理器里属于该驱动的端口名。用来发现孤儿设备。"""
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-PnpDevice -Class Ports | "
                f"Where-Object {{$_.FriendlyName -like '*{prefix}*'}} | "
                "Select-Object -ExpandProperty FriendlyName",
            ],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    text = completed.stdout.decode("utf-8", errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


def numbers_in(names: list[str]) -> set[str]:
    found: set[str] = set()
    for name in names:
        found.update(_COM.findall(name))
    return found


def cmd_orphans(_args) -> int:
    """列出 HHD 里存在 PnP 节点、却不在桥接配置中的端口。

    孤儿是 `rspcli -delete N` 只删一端的产物：桥接配置里没有它，设备节点
    却还在。清理办法是对它单独发一次 `-delete`。
    """
    backend = backend_or_none("hhd")
    if backend is None:
        return 1

    try:
        bridges = backend.list_ports()
    except DriverError as exc:
        show("读取桥接配置", False, str(exc).splitlines()[0])
        return 1

    configured = {p.com_name.upper() for p in bridges} | {p.peer.upper() for p in bridges}
    present = pnp_ports("HHD")
    orphans = sorted(
        name
        for name in present
        if (match := _COM.search(name)) and f"COM{match.group(1)}".upper() not in configured
    )

    if not orphans:
        show("孤儿端口", True, "无")
        return 0

    show("孤儿端口", False, f"{len(orphans)} 个")
    for name in orphans:
        print(f"         {name}")
    numbers = numbers_in(orphans)
    if numbers:
        print(f"         清理：rspcli -delete {' 或 -delete '.join(sorted(numbers))}")
    return 1


def cmd_roundtrip(args) -> int:
    """建一对、确认列出、删掉、确认两端都没了。"""
    name = args.backend
    backend = backend_or_none(name)
    if backend is None:
        return 1

    if not is_admin():
        show("管理员权限", False, "创建/删除需要提权，请以管理员身份运行")
        return 1

    number = args.number
    created: VirtualPort | None = None
    failed = 0

    try:
        before = {p.com_name.upper() for p in backend.list_ports()}
        print(f"  创建前已有: {sorted(before) or '（无）'}")

        try:
            created = backend.create(number)
        except DriverError as exc:
            show(f"创建 COM{number}/{number + 1}", False, str(exc).splitlines()[0])
            return 1
        show("创建", True, f"{created.com_name}<->{created.peer}")

        listed = {p.com_name.upper() for p in backend.list_ports()}
        present = created.com_name.upper() in listed
        show("列举能看到刚建的对", present, "" if present else f"列表: {sorted(listed)}")
        if not present:
            failed += 1

        # 真开一次，确认不是只有名字没有设备
        try:
            import serial

            with serial.Serial(created.com_name, 115200, timeout=1):
                pass
            show("端口能打开", True)
        except Exception as exc:  # 驱动/系统抛什么都有可能
            show("端口能打开", False, f"{type(exc).__name__}: {exc}")
            failed += 1

    finally:
        if created is not None:
            try:
                backend.delete(created)
                show("删除", True)
            except DriverError as exc:
                show("删除", False, str(exc).splitlines()[0])
                failed += 1
            else:
                after = {p.com_name.upper() for p in backend.list_ports()}
                gone = created.com_name.upper() not in after and created.peer.upper() not in after
                show("两端都已消失", gone, "" if gone else f"残留: {sorted(after)}")
                if not gone:
                    failed += 1

    return 1 if failed else 0


def cmd_all(args) -> int:
    print("=== 列举 ===")
    failed = cmd_list(args)
    print()
    print("=== 孤儿检测 ===")
    failed += cmd_orphans(args)
    print()
    print("=== 建删往返 ===")
    failed += cmd_roundtrip(args)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="驱动层真机自检")
    parser.add_argument("--backend", default="hhd", choices=list(BACKEND_NAMES))
    parser.add_argument("--number", type=int, default=DEFAULT_NUMBER)

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="两个后端各列一次")
    commands.add_parser("orphans", help="找 PnP 有、桥接配置没有的端口")
    commands.add_parser("roundtrip", help="建一对再删掉，验证成对删除")
    commands.add_parser("all", help="全部跑一遍")

    args = parser.parse_args(argv)
    handler = {
        "list": cmd_list,
        "orphans": cmd_orphans,
        "roundtrip": cmd_roundtrip,
        "all": cmd_all,
    }[args.command]
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
