"""许可全文的定位。

LGPL-3.0 第 4(b) 条要求随目标代码附 GPL-3.0 与 LGPL-3.0 全文，所以这两份文件
必须真的存在于用户拿到的目录里，而不只是躺在仓库里。

开发时从仓库根的 `LICENSES/` 读；打包后（`sys.frozen`）从 exe 旁边读——
`scripts/build.py` 会把 `LICENSES/` 整个拷进 dist 目录。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

LGPL = "LGPL-3.0.txt"
GPL = "GPL-3.0.txt"

# 随包分发的许可全文。顺序即关于对话框里的展示顺序。
BUNDLED_LICENSES = (LGPL, GPL)


def licenses_dir() -> Path:
    """许可目录：打包后在 exe 旁边，开发时在仓库根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "LICENSES"
    return REPOSITORY_ROOT / "LICENSES"


def license_path(name: str) -> Path:
    """某份许可全文的完整路径。不检查存在性，便于调用方自己决定怎么报错。"""
    return licenses_dir() / name


def license_text(name: str) -> str:
    """读取许可全文。缺失时抛 FileNotFoundError，并在消息里写明期望位置。"""
    path = license_path(name)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(
            f"找不到许可全文 {name}：期望位置 {path}。"
            "打包产物应包含 LICENSES 目录，请检查 scripts/build.py 的拷贝步骤。"
        ) from exc
