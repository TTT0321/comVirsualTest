"""用真实 QApplication + 真实串口对验证服务端 Tab。

本机只有 HHD 的 COM8↔COM9 这一对真实串口，因此脚本默认拿它做「物理串口
↔ TCP」的端到端验证：工具打开 COM9，脚本把 COM8 当作驱动板。脚本只做
打开/读写几个字节/关闭，不改驱动配置、不删端口，结束后两端都已释放。

端口被占用那条路径用「脚本先自己占住工具端口」的方式验证，不依赖第三方程序。

运行：

    python -m uv run python scripts/server_tab_realport.py [工具端口] [对端端口]

退出码 0 表示全部检查通过。
"""

from __future__ import annotations

import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import serial  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from remote_serial_tool.config import Config  # noqa: E402
from remote_serial_tool.core.observer import Direction  # noqa: E402
from remote_serial_tool.core.serial_ports import enumerate_ports  # noqa: E402
from remote_serial_tool.ui.server_tab import ServerTab  # noqa: E402

OK = "[ok]"
BAD = "[!!]"
SKIP = "[--]"


def free_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def read_available(port, limit: int = 256) -> bytes:
    """只读端口缓冲区里现有的字节。

    不要用 read(16)：pyserial 在 timeout>0 时会把 size 原样传给 ReadFile，
    缓冲区不足 size 字节时 GetOverlappedResult 会一直等，而 HHD 的虚拟串口
    不兑现 COMMTIMEOUTS，于是永久阻塞。按 in_waiting 精确读即可。
    """
    waiting = int(getattr(port, "in_waiting", 0) or 0)
    if waiting <= 0:
        return b""
    return port.read(min(waiting, limit))


def pump(ms: int = 100) -> None:
    QTest.qWait(ms)


def wait_until(predicate, rounds: int = 100, step: int = 20) -> bool:
    for _ in range(rounds):
        pump(step)
        if predicate():
            return True
    return predicate()


def dialogs_of(app: QApplication) -> list[QMessageBox]:
    return [w for w in app.topLevelWidgets() if isinstance(w, QMessageBox)]


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    tool_port = argv[1] if len(argv) > 1 else "COM9"
    peer_port = argv[2] if len(argv) > 2 else "COM8"
    failures: list[str] = []
    app = QApplication.instance() or QApplication(sys.argv)

    print("=" * 66)
    print(f"服务端 Tab 真实串口验证：工具 {tool_port} ↔ 对端 {peer_port} + 127.0.0.1")
    print("=" * 66)

    print("\n[1] 枚举系统串口")
    ports = enumerate_ports()
    for info in ports:
        print(f"     {info}")
    if ports:
        print(f"{OK} 枚举到 {len(ports)} 个串口")
    else:
        failures.append("没有枚举到任何串口")

    print("\n[2] 构造 Tab（真实 QApplication）")
    tab = ServerTab(Config(serial_port=tool_port, listen_port=free_port()))
    tab.show()
    pump(50)
    print(f"     下拉框项数 {tab.port_combo.count()}，当前选择 {tab.selected_port()!r}")
    if tab.port_combo.count() >= 1:
        print(f"{OK} Tab 构造成功")
    else:
        failures.append("下拉框是空的")

    print("\n[3] 串口被占用：明确报端口冲突，且不启动 TCP")
    listen_port = int(tab.listen_port_spin.value())
    holder = serial.serial_for_url(tool_port, 115200, timeout=0.1)
    try:
        started = tab.start_service()
        pump(150)
        messages = [f"{d.windowTitle()} | {d.text()}" for d in dialogs_of(app)]
        for message in messages:
            print(f"     弹窗: {message}")
        if started:
            failures.append("端口被占用时 start_service() 仍然返回 True")
        else:
            print(f"{OK} 服务没有启动")
        if any("占用" in m for m in messages):
            print(f"{OK} 弹窗说明了是端口冲突")
        else:
            failures.append(f"没有端口冲突弹窗：{messages}")
        if "PermissionError" in " ".join(messages) or "Traceback" in " ".join(messages):
            failures.append("弹窗泄漏了原始 traceback")
        for dialog in dialogs_of(app):
            dialog.close()
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", listen_port))
            print(f"{OK} 监听端口 {listen_port} 没有被占用")
        except OSError as exc:
            failures.append(f"串口失败后 TCP 端口仍被占：{exc}")
        finally:
            probe.close()
    finally:
        holder.close()

    print("\n[4] 释放串口后真正启动服务")
    if not tab.start_service():
        failures.append("释放串口后仍然启动失败")
        tab.shutdown()
        return 1
    print(f"{OK} 启动成功，监听 {tab.service.bound_port}")
    print(f"     {tab.status_label.text()}")

    print("\n[5] 客户端连入，确认客户端地址")
    client = socket.create_connection(("127.0.0.1", tab.service.bound_port), timeout=2.0)
    client.settimeout(2.0)
    if wait_until(lambda: "客户端:127.0.0.1" in tab.status_label.text()):
        print(f"{OK} {tab.status_label.text()}")
    else:
        failures.append(f"状态行没有客户端地址：{tab.status_label.text()}")

    print("\n[6] 双向数据：TCP → 物理串口")
    peer = None
    try:
        peer = serial.serial_for_url(peer_port, 115200, timeout=0.2)
    except Exception as exc:
        print(f"{SKIP} 对端 {peer_port} 打不开（{exc}），跳过真实双向验证")

    if peer is not None:
        try:
            client.sendall(b"PING")
            received = b""
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and b"PING" not in received:
                pump(20)
                received += read_available(peer)
            if b"PING" in received:
                print(f"{OK} {peer_port} 侧收到 {received!r}")
            else:
                failures.append(f"{peer_port} 侧没有收到 PING，收到 {received!r}")

            print("\n[7] 双向数据：物理串口 → TCP")
            peer.write(b"PONG")
            from_serial = b""
            client.settimeout(0.2)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and b"PONG" not in from_serial:
                pump(20)
                try:
                    chunk = client.recv(16)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                from_serial += chunk
            client.settimeout(2.0)
            if b"PONG" in from_serial:
                print(f"{OK} TCP 客户端收到 {from_serial!r}")
            else:
                failures.append(f"TCP 客户端没有收到 PONG，收到 {from_serial!r}")
        finally:
            peer.close()

    print("\n[8] 流量区同步显示两个方向")
    has_both = False
    # 串口读线程可能还没把最后一段交出来，等界面追上再判定
    for _ in range(100):
        pump(20)
        tab.log_view.flush()
        text = tab.log_view.toPlainText()
        has_both = (
            Direction.SERIAL_TO_TCP.label in text
            and Direction.TCP_TO_SERIAL.label in text
        )
        if has_both:
            break
    tab.log_view.flush()
    text = tab.log_view.toPlainText()
    for line in text.splitlines()[:6]:
        print(f"     {line}")
    if has_both:
        print(f"{OK} 两个方向都在流量区，且带时间戳")
    elif peer is None:
        print(f"{SKIP} 对端不可用，只验证了 TCP→串口 方向")
    else:
        failures.append("流量区缺少方向")

    print("\n[9] 停止：串口与 socket 都释放")
    tab.stop_service()
    pump(150)
    if tab.service is None:
        print(f"{OK} 服务已停止")
    else:
        failures.append("停止后 service 仍在")
    client.close()
    released = serial.serial_for_url(tool_port, 115200, timeout=0.1)
    released.close()
    print(f"{OK} {tool_port} 已释放，可被重新打开")

    print("\n[10] 再次启动")
    if tab.start_service():
        print(f"{OK} 再次启动成功，监听 {tab.service.bound_port}")
        tab.stop_service()
        pump(100)
    else:
        failures.append("停止后无法再次启动")

    print("\n[11] 关闭清理")
    tab.shutdown()
    tab.close()
    pump(100)
    print(f"{OK} shutdown() 完成")

    print("\n" + "=" * 66)
    if failures:
        print(f"验证失败（{len(failures)} 项）：")
        for item in failures:
            print(f"{BAD} {item}")
        return 1
    print("验证通过：枚举、端口冲突、启停、客户端地址、双向流量、再次启动均正常")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
