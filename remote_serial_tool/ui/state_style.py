"""状态行的配色：两个角色共用同一套。

服务端与客户端的状态词不同（空闲 vs 已停止），但同一个状态必须是同一种
颜色——用户在两个 Tab 之间来回看，颜色不一致会读成两种不同的状态。
"""

from __future__ import annotations

from remote_serial_tool.core.tunnel import TunnelState

# 状态点与文字的配色：运行中绿、连接中/重试中黄、空闲灰
STATE_COLORS = {
    TunnelState.IDLE: "#8b949e",
    TunnelState.CONNECTING: "#d29922",
    TunnelState.RUNNING: "#3fb950",
    TunnelState.RETRYING: "#d29922",
}
