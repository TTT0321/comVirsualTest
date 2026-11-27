"""旁观：把隧道两个方向流动的字节扇出给多个消费者（UI / 文件）。

本票只定义方向枚举与流量回调的数据形状，扇出逻辑随隧道一起实现。
"""

from __future__ import annotations

from enum import Enum


class Direction(Enum):
    """流量方向。UI 用颜色区分，日志文件用标记区分。"""

    SERIAL_TO_TCP = "串口→TCP"
    TCP_TO_SERIAL = "TCP→串口"

    @property
    def label(self) -> str:
        return self.value
