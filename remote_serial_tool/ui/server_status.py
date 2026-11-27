"""服务端 Tab 的非可视部分：状态行文字与串口参数取值。

这些是纯函数/纯数据，不碰 widget，因此可以脱离 QApplication 单测。
界面只负责把它们的输出摆到标签上。
"""

from __future__ import annotations

from dataclasses import dataclass

from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState

# 状态点与文字的配色：运行中绿、连接中/重试中黄、空闲灰
STATE_COLORS = {
    TunnelState.IDLE: "#8b949e",
    TunnelState.CONNECTING: "#d29922",
    TunnelState.RUNNING: "#3fb950",
    TunnelState.RETRYING: "#d29922",
}

STATE_LABELS = {
    TunnelState.IDLE: "已停止",
    TunnelState.CONNECTING: "等待客户端连接",
    TunnelState.RUNNING: "运行中",
    TunnelState.RETRYING: "客户端已断开，继续监听",
}


@dataclass(frozen=True, slots=True)
class StatusLine:
    """状态栏的一行文字，拆成带颜色的状态词与其余部分。"""

    state_text: str
    color: str
    detail: str

    def text(self) -> str:
        return f"{self.state_text}    {self.detail}" if self.detail else self.state_text


def status_line(
    state: TunnelState,
    *,
    port: int = 0,
    peer: str = "",
    stats: TunnelStats | None = None,
) -> StatusLine:
    """状态栏：`●运行中  监听:8888  客户端:192.168.1.5:52133  串口收:0 TCP收:0`。"""
    counts = stats if stats is not None else TunnelStats()
    parts: list[str] = []
    if port:
        parts.append(f"监听:{port}")
    if peer:
        parts.append(f"客户端:{peer}")
    parts.append(f"串口收:{counts.a_to_b_bytes}")
    parts.append(f"TCP收:{counts.b_to_a_bytes}")
    return StatusLine(
        state_text=STATE_LABELS.get(state, str(state)),
        color=STATE_COLORS.get(state, STATE_COLORS[TunnelState.IDLE]),
        detail="  ".join(parts),
    )
