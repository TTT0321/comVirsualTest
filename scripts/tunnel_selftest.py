"""隧道自检脚本：用两条内存传输把隧道跑起来，打印双向流量。

不需要串口、不需要网络、不需要界面，也不需要装驱动。运行：

    python -m uv run python scripts/tunnel_selftest.py

退出码 0 表示全部自检通过。
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from remote_serial_tool.core import (  # noqa: E402
    Direction,
    Transport,
    Tunnel,
    TunnelState,
)

EOF = object()

# 控制台编码可能是 GBK，这些记号用纯 ASCII 才不会在打印时炸掉
OK = "[ok]"
BAD = "[!!]"
DOT = " - "


def _make_stdout_safe() -> None:
    """尽量让中文能打印出来，实在不行就替换掉而不是抛异常。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class MemoryTransport(Transport):
    """内存里的一条传输，模拟虚拟串口对的一端或一条 TCP 连接。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self._inbox: queue.Queue[object] = queue.Queue()
        self._closed = threading.Event()
        self.written: list[bytes] = []

    def read(self) -> bytes:
        item = self._inbox.get()
        if item is EOF:
            self._inbox.put(EOF)
            return b""
        return item  # type: ignore[return-value]

    def write(self, data: bytes) -> None:
        self.written.append(data)

    def close(self) -> None:
        self._closed.set()
        self._inbox.put(EOF)

    @property
    def is_closed(self) -> bool:
        return self._closed.is_set()

    def send(self, data: bytes) -> None:
        self._inbox.put(data)

    def send_eof(self) -> None:
        self._inbox.put(EOF)


def wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def main() -> int:
    _make_stdout_safe()

    print("=" * 66)
    print("隧道自检：两条内存传输，不碰真实 I/O")
    print("=" * 66)

    failures: list[str] = []
    a = MemoryTransport("A/虚拟串口侧")
    opened: list[MemoryTransport] = []

    def open_b() -> MemoryTransport:
        b = MemoryTransport(f"B{len(opened) + 1}/网络侧")
        opened.append(b)
        print(f"{DOT}建立 B 侧传输 {b.name}")
        return b

    def on_state(old: TunnelState, new: TunnelState) -> None:
        print(f"{DOT}状态 {old} -> {new}")

    def on_traffic(direction: Direction, timestamp: float, data: bytes) -> None:
        print(f"{DOT}流量 {direction} {data!r}")

    tunnel = Tunnel(a, open_b, on_state=on_state, on_traffic=on_traffic)

    print("\n[1] 启动隧道")
    tunnel.start()
    if wait_until(lambda: tunnel.state is TunnelState.RUNNING):
        print(f"{OK} 进入 {tunnel.state}")
    else:
        failures.append(f"启动后没有进入 Running，停在 {tunnel.state}")

    print("\n[2] 双向透传")
    a.send(b"\xaa\x55\x01\x02")
    if wait_until(lambda: opened[0].written == [b"\xaa\x55\x01\x02"]):
        print(f"{OK} A 端写入的字节出现在 B 端")
    else:
        failures.append(f"A->B 未透传，B 端收到 {opened[0].written!r}")

    opened[0].send(b"\xaa\x55\x0f\x3c")
    if wait_until(lambda: a.written == [b"\xaa\x55\x0f\x3c"]):
        print(f"{OK} B 端写入的字节出现在 A 端")
    else:
        failures.append(f"B->A 未透传，A 端收到 {a.written!r}")

    print("\n[3] 断开 B 侧，检查 A 侧是否保持打开")
    opened[0].send_eof()
    if wait_until(lambda: tunnel.state is TunnelState.RETRYING):
        print(f"{OK} 进入 {tunnel.state}")
    else:
        failures.append(f"B 侧断开后没有进入 Retrying，停在 {tunnel.state}")
    if a.is_closed:
        failures.append("Retrying 期间 A 侧被关闭——第三方程序会看到端口消失")
    else:
        print(f"{OK} A 侧仍然打开（关键约束）")

    print("\n[4] 等待 3 秒自动重连")
    if wait_until(lambda: tunnel.state is TunnelState.RUNNING, timeout=8.0):
        print(f"{OK} 重连成功，进入 {tunnel.state}，共建立 {len(opened)} 条 B 侧传输")
    else:
        failures.append(f"3 秒后没有自动重连，停在 {tunnel.state}")

    print("\n[5] 重连后流量是否恢复")
    if len(opened) >= 2:
        a.send(b"after-reconnect")
        if wait_until(lambda: opened[-1].written == [b"after-reconnect"]):
            print(f"{OK} 重连后 A -> B 恢复")
        else:
            failures.append(f"重连后 A->B 未恢复，收到 {opened[-1].written!r}")
    else:
        failures.append("没有建立第二条 B 侧传输")

    print("\n[6] 计数")
    stats = tunnel.stats()
    print(
        f"{DOT}A->B {stats.a_to_b_bytes} 字节 / "
        f"B->A {stats.b_to_a_bytes} 字节 / 重连 {stats.reconnects} 次"
    )
    if stats.a_to_b_bytes == 0 or stats.b_to_a_bytes == 0:
        failures.append(f"计数不对：{stats}")

    print("\n[7] 停止")
    tunnel.stop()
    if tunnel.state is TunnelState.IDLE:
        print(f"{OK} 回到 Idle")
    else:
        failures.append(f"stop() 之后不是 Idle，而是 {tunnel.state}")

    print("\n" + "=" * 66)
    if failures:
        print(f"自检失败（{len(failures)} 项）：")
        for item in failures:
            print(f"{BAD} {item}")
        return 1

    print("自检通过：双向透传、Retrying 保持 A 侧打开、3 秒重连、计数均正常")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
