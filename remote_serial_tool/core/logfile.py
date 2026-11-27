"""把流量日志保存到文件（spec 用户故事 21）。

界面用保存对话框拿到路径，真正的写入在这里——纯文件操作，不依赖 Qt，
因此「文件里到底写了什么」可以脱离界面测。

只写不追加：保存的是用户当下看到的这一段内容（行数上限之内的），而不是
悄悄把多次运行攒进同一个文件。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

LOG_FILE_SUFFIX = ".txt"

# 保存对话框的默认文件名。带时刻是为了连存两次不会互相覆盖。
_NAME_TEMPLATE = "流量日志-{moment:%Y%m%d-%H%M%S}"


def default_log_name(now: datetime | None = None) -> str:
    """保存对话框里的默认文件名，例如 `流量日志-20261128-104500.txt`。"""
    moment = now if now is not None else datetime.now()
    return f"{_NAME_TEMPLATE.format(moment=moment)}{LOG_FILE_SUFFIX}"


def write_log(path: str | Path, text: str) -> Path:
    """把流量文本写成 UTF-8 文件，返回实际写入的路径。

    末尾补一个换行：日志文件的最后一行没有换行时，多数工具会在后面
    追加内容时把它接到同一行上。空文本写成空文件而不是补一个换行，
    「没抓到流量」与「抓到一行空行」不该看起来一样。

    失败抛 OSError，由界面决定怎么提示——静默失败会让用户以为存好了。
    """
    target = Path(path)
    content = text if not text or text.endswith("\n") else text + "\n"
    target.write_text(content, encoding="utf-8")
    return target
