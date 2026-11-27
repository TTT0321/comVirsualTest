"""客户端状态行与占用端口取值的非可视部分。

这些是纯函数/纯数据，不碰 widget，因此可以脱离 QApplication 单测。界面
只负责把它们的输出摆到标签与下拉框上。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import VirtualPort
from remote_serial_tool.ui.state_style import STATE_COLORS

# 客户端的状态词。与服务端的区别在于「空闲」是「未连接」而不是
# 「已停止」，重连中要明确告诉用户「虚拟串口仍保持打开」——那正是用户
# 此刻最担心的事。配色与服务端共用 STATE_COLORS。
STATE_LABELS = {
    TunnelState.IDLE: "空闲",
    TunnelState.CONNECTING: "连接中",
    TunnelState.RUNNING: "运行中",
    TunnelState.RETRYING: "重连中（虚拟串口保持打开）",
}


class ClientStatusLine:
    """状态栏的一行文字，拆成带颜色的状态词与其余部分。"""

    def __init__(self, state_text: str, color: str, detail: str) -> None:
        self.state_text = state_text
        self.color = color
        self.detail = detail

    def text(self) -> str:
        return f"{self.state_text}    {self.detail}" if self.detail else self.state_text


def status_line(
    state: TunnelState,
    *,
    remote: str = "",
    port: str = "",
    stats: TunnelStats | None = None,
) -> ClientStatusLine:
    """状态栏：`●运行中  远程:192.168.1.100:8888  占用:COM10  串口收:0 TCP收:0`。

    方向词从第三方程序的视角取：`串口收` 是第三方程序发出去、经虚拟串口
    进隧道的字节，`TCP收` 是服务端发回来、经虚拟串口交给第三方程序的字节。
    """
    counts = stats if stats is not None else TunnelStats()
    parts: list[str] = []
    if remote:
        parts.append(f"远程:{remote}")
    if port:
        parts.append(f"占用:{port}")
    parts.append(f"串口收:{counts.a_to_b_bytes}")
    parts.append(f"TCP收:{counts.b_to_a_bytes}")
    if counts.reconnects:
        parts.append(f"重连:{counts.reconnects} 次")
    return ClientStatusLine(
        state_text=STATE_LABELS.get(state, str(state)),
        color=STATE_COLORS.get(state, STATE_COLORS[TunnelState.IDLE]),
        detail="  ".join(parts),
    )


# ---- 占用哪一端虚拟串口 ----

_PORT_NUMBER = re.compile(r"(\d+)")


@dataclass(frozen=True, slots=True)
class OccupyChoice:
    """端口下拉框里的一项：工具占这一端，对端留给第三方程序。"""

    port: str
    peer: str
    backend_name: str = ""

    @property
    def label(self) -> str:
        return f"{self.port}（对端 {self.peer}）" if self.peer else self.port


def port_label(port: VirtualPort) -> str:
    """虚拟串口对在列表里的一行文字：`COM5  ↔  COM6`。

    两端都列出来：用户要同时知道占用哪一端、该把哪一端交给第三方程序。
    只有一端有名字时就不加箭头，免得出现 `COM5  ↔  ` 这种半截文字。
    """
    if port.com_name and port.peer:
        return f"{port.com_name}  ↔  {port.peer}"
    return port.com_name or port.peer or "(未命名)"


def _port_sort_key(port: str) -> tuple[int, str]:
    """按 COM 号排序，而不是按字符串——否则 COM10 会排在 COM9 前面。"""
    match = _PORT_NUMBER.search(port)
    if match is None:
        return (1 << 30, port)
    return (int(match.group(1)), port)


def occupy_choices(ports: list[VirtualPort]) -> list[OccupyChoice]:
    """把已创建的虚拟串口对展开成「可以占用的一端」。

    端口对的两端都能占用，因此一对端口贡献两个候选项；每项都标出对端
    是哪个口，用户才知道该把哪个 COM 名交给第三方程序。未命名的端口与
    重复项一律丢掉。
    """
    choices: list[OccupyChoice] = []
    seen: set[str] = set()
    # 没有端口名的条目整条丢掉：驱动没报全，连它的对端也无从归属
    named = [port for port in ports if port.com_name]

    for port in named:
        if port.com_name in seen:
            continue
        seen.add(port.com_name)
        choices.append(
            OccupyChoice(port.com_name, port.peer, port.backend_name)
        )

    for port in named:
        peer = port.peer
        if not peer or peer in seen:
            continue
        seen.add(peer)
        # 对端那一项的反向指向原端口，用户才知道它属于哪一对
        choices.append(OccupyChoice(peer, port.com_name, port.backend_name))

    return sorted(choices, key=lambda choice: _port_sort_key(choice.port))


def choose_occupancy(choices: list[OccupyChoice], previous: str = "") -> str:
    """尽量保留用户上次的选择，它已经不在了就退回第一个。"""
    names = [choice.port for choice in choices]
    if previous and previous in names:
        return previous
    return names[0] if names else ""
