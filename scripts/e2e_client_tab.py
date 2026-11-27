"""端到端验收：真实 HHD 虚拟串口对 + 真实 TCP 回环。

用本机 COM8↔COM9（用户手工创建，**不删除**）：工具占用 COM8，第三方程序
按 `serial.Serial("COM9", 115200)` 打开对端。验证：

1. 双向数据经隧道流动，工具旁观到两个方向；
2. 杀掉 TCP 连接 → 状态变重连中，**COM9 仍能被另一个进程打开**（端口没消失）；
3. 服务端恢复 → 自动重连成功，数据继续流动；
4. 断开 → 释放所有资源，COM8/COM9 都能重新打开。

这不是 pytest 用例（需要真实硬件），只在本机手工跑一次。
"""

from __future__ import annotations

import socket
import threading
import time

import serial

from remote_serial_tool.core.client_service import ClientService
from remote_serial_tool.core.observer import Direction
from remote_serial_tool.core.serial_ports import SerialSettings
from remote_serial_tool.core.tunnel import TunnelState

TOOL_PORT = "COM8"      # 工具占用的一端
THIRD_PARTY_PORT = "COM9"  # 第三方程序占用的一端
FAILURES: list[str] = []


def check(label: str, condition: bool) -> None:
    print(("  OK   " if condition else "  FAIL ") + label)
    if not condition:
        FAILURES.append(label)


def wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class Server:
    """扮演实验室电脑的 TCP 服务端，可反复重启以模拟断网/恢复。"""

    def __init__(self, port: int = 0) -> None:
        self._sock: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.port = port
        self.start()

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.port))
        sock.listen(4)
        sock.settimeout(0.2)
        self.port = sock.getsockname()[1]
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            conn.settimeout(0.2)
            self._conn = conn

    @property
    def conn(self) -> socket.socket | None:
        return self._conn

    def recv_exactly(self, size: int, timeout: float = 5.0) -> bytes:
        """凑够 size 字节再返回。

        隧道按串口的 in_waiting 分片转发，一次 recv 可能只拿到一部分，
        所以不能拿单次 recv 的返回值跟整段期望值比。
        """
        deadline = time.monotonic() + timeout
        chunks = b""
        while len(chunks) < size and time.monotonic() < deadline:
            conn = self._conn
            if conn is None:
                time.sleep(0.01)
                continue
            try:
                chunk = conn.recv(size - len(chunks))
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                break
            if not chunk:
                break
            chunks += chunk
        return chunks

    def send(self, data: bytes) -> None:
        assert self._conn is not None, "还没有客户端连进来"
        self._conn.sendall(data)

    def drop_client(self) -> None:
        """服务端主动断开连接（模拟服务端停止或网络中断）。"""
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def stop(self) -> None:
        self._stop.set()
        self.drop_client()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def can_open(port: str) -> bool:
    """另一个进程能否打开这个 COM 口——端口是否仍然存在。

    注意 Windows 上 COM 口是独占的：第三方程序还占着它时，这里**必然**
    打不开，那是独占而不是端口消失。要判断端口是否存在，得在没人占着它
    的时候试。
    """
    try:
        with serial.Serial(port, 115200, timeout=0.2):
            return True
    except Exception as exc:  # noqa: BLE001
        print(f"       打开 {port} 失败：{exc}")
        return False


def exists_without_holding(port: str) -> bool:
    """端口是否仍然存在：只在没人占用时才真的能开，所以分两种情况看。"""
    try:
        with serial.Serial(port, 115200, timeout=0.2):
            return True
    except Exception as exc:  # noqa: BLE001
        # 被占用说明端口在（只是独占），不存在才是真消失
        text = str(exc)
        return "PermissionError" in text or "拒绝访问" in text


def main() -> int:
    print("== 准备 ==")
    print(f"工具占用 {TOOL_PORT}，第三方程序占用 {THIRD_PARTY_PORT}")
    server = Server()
    traffic: list[tuple[Direction, float, bytes]] = []
    states: list[TunnelState] = []
    service = ClientService(
        SerialSettings(TOOL_PORT, 115200, 8, "None", "1"),
        "127.0.0.1",
        server.port,
        on_state=lambda old, new: states.append(new),
        on_traffic=lambda d, ts, data: traffic.append((d, ts, data)),
    )

    third_party = None
    try:
        print("\n== 1. 连接 ==")
        service.start()
        check(
            "状态变为运行中",
            wait_for(lambda: service.state is TunnelState.RUNNING),
        )

        print("\n== 2. 第三方程序打开对端 ==")
        third_party = serial.Serial(THIRD_PARTY_PORT, 115200, timeout=2.0)
        check(f"serial.Serial({THIRD_PARTY_PORT!r}, 115200) 能打开", third_party.is_open)

        print("\n== 3. 第三方 → 远程 ==")
        third_party.write(b"\xaa\x55\x01\x02")
        third_party.flush()
        check("远程端收到第三方发出的字节", server.recv_exactly(4) == b"\xaa\x55\x01\x02")

        print("\n== 4. 远程 → 第三方 ==")
        server.send(b"\x0f\x3c")
        check(
            "第三方程序收到远程发来的字节",
            wait_for(lambda: third_party.read(2) == b"\x0f\x3c"),
        )

        print("\n== 5. 工具旁观到两个方向 ==")
        check(
            "流量区看到 串口→TCP 与 TCP→串口",
            {d for d, _, _ in traffic} == {
                Direction.SERIAL_TO_TCP,
                Direction.TCP_TO_SERIAL,
            },
        )
        check("流量带时间戳", all(ts > 0 for _, ts, _ in traffic))

        print("\n== 6. 网络中断 ==")
        server.drop_client()
        check(
            "状态变为重连中",
            wait_for(lambda: service.state is TunnelState.RETRYING),
        )
        # 关键断言：第三方程序仍占着 COM9，而且端口本身没消失
        check("第三方程序的原句柄仍可用", third_party.is_open)
        check(
            f"重连期间 {THIRD_PARTY_PORT} 仍然存在（端口没消失）",
            exists_without_holding(THIRD_PARTY_PORT),
        )

        print("\n== 7. 网络恢复后自动重连 ==")
        check(
            "自动重连成功，状态回到运行中",
            wait_for(lambda: service.state is TunnelState.RUNNING, timeout=12.0),
        )
        # 新连接上数据继续流动
        third_party.write(b"after-reconnect")
        third_party.flush()
        check("重连后数据继续流动", server.recv_exactly(15) == b"after-reconnect")

        print("\n== 8. 服务端主动停止 ==")
        server.drop_client()
        check(
            "服务端停止后进入重连中且不崩溃",
            wait_for(lambda: service.state is TunnelState.RETRYING),
        )

        print("\n== 9. 断开释放所有资源 ==")
        service.stop()
        check("状态回到空闲", service.state is TunnelState.IDLE)
        if third_party is not None:
            third_party.close()
            third_party = None
        check(f"{TOOL_PORT} 能被重新打开", can_open(TOOL_PORT))
        check(f"{THIRD_PARTY_PORT} 能被重新打开", can_open(THIRD_PARTY_PORT))

        print("\n== 线程检查 ==")
        leaked = [
            t for t in threading.enumerate() if t.is_alive() and "tunnel" in t.name.lower()
        ]
        check("没有残留的隧道线程", leaked == [])
        if leaked:
            print(f"       残留：{leaked}")

        print("\n== 状态迁移 ==")
        print("       " + " → ".join(s.value for s in states))

    finally:
        if third_party is not None:
            try:
                third_party.close()
            except Exception:  # noqa: BLE001
                pass
        service.stop()
        server.stop()

    print()
    if FAILURES:
        print(f"FAILED ({len(FAILURES)}):")
        for item in FAILURES:
            print(f"  - {item}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
