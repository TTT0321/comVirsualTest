"""配置持久化：JSON 文件，与 v5 一致地放在程序旁边。

读写都容忍异常：配置损坏或目录不可写时回落到缺省值，绝不因为配置问题让工具起不来。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

CONFIG_ENV_VAR = "REMOTE_SERIAL_TOOL_CONFIG"
CONFIG_FILE_NAME = "config.json"


def application_dir() -> Path:
    """程序所在目录。打包后是 exe 目录，开发时是仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def default_config_path() -> Path:
    """配置文件位置：与 v5 一样放在程序旁边，便于携带与手工编辑。"""
    override = os.environ.get(CONFIG_ENV_VAR)
    if override:
        return Path(override)
    return application_dir() / CONFIG_FILE_NAME


@dataclass
class Config:
    """工具的全部可持久化参数。字段名即 JSON 键名。"""

    # 服务端：物理串口参数
    serial_port: str = ""
    baudrate: int = 115200
    bytesize: int = 8
    parity: str = "N"
    stopbits: int = 1
    # 服务端：TCP 监听端口
    listen_port: int = 8888
    # 客户端：远程地址与端口
    remote_host: str = "192.168.1.100"
    remote_port: int = 8888
    # 日志视图行数上限
    max_log_lines: int = 50000
    # 驱动后端选择与它的可执行文件路径。两个名字都统一在「后端」上：
    # 一个概念一个名字，避免 driver_path 与 backend 看起来像两回事。
    backend: str = "hhd"
    backend_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path | None = None) -> bool:
        """写入 JSON，返回是否成功。失败不抛异常——配置不该让工具退出。"""
        target = Path(path) if path is not None else default_config_path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            return False
        return True

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        """读取 JSON。文件缺失、损坏或类型不符时回落到缺省值。"""
        target = Path(path) if path is not None else default_config_path()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in raw.items() if k in known}
        try:
            return cls(**values)
        except TypeError:
            return cls()
