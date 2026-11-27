"""在真实 QApplication 下把服务端 Tab 搭起来，并跑一次离线冒烟。

不碰真实串口：端口枚举与串口打开都被替身接管。TCP 用 127.0.0.1 的临时
端口。运行：

    python -m uv run python scripts/server_tab_smoke.py

退出码 0 表示全部检查通过。
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from remote_serial_tool.config import Config  # noqa: E402
from remote_serial_tool.core.observer import Direction  # noqa: E402
from remote_serial_tool.core.serial_ports import SerialPortInfo  # noqa: E402
from remote_serial_tool.core.server_service import ServerService  # noqa: E402
from remote_serial_tool.core.tunnel import TunnelState  # noqa: E402
from remote_serial_tool.ui.server_tab import ServerTab  # noqa: E402

OK = "[ok]"
BAD = "[!!]"


class FakeSerial:
    """与测试里同形的内存串口。"""

    def __init__(self, **kwargs) -> None:
        self.port = kwargs.get("port", "")
        self.settings = kwargs
        self.is_open = True
        self.timeout = 0.05
        self.written: list[bytes] = []
        self.closed = 0
        self._pending: list[bytes] = []

    @property
    def in_waiting(self) -> int:
        return len(self._pending[0]) if self._pending else 0

    def read(self, size: int = 1) -> bytes:
        if not self.is_open:
            raise OSError("port closed")
        if not self._pending:
            return b""
        return self._pending.pop(0)

    def write(self, data: bytes) -> None:
        self.written.append(data)

    def cancel_read(self) -> None:
        pass

    def close(self) -> None:
        self.closed += 1
        self.is_open = False

    def feed(self, data: bytes) -> None:
        self._pending.append(data)


def free_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def pump(ms: int = 150) -> None:
    """让 Qt 事件循环跑一会儿，把排队信号消化掉。"""
    QTest.qWait(ms)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    failures: list[str] = []
    app = QApplication.instance() or QApplication(sys.argv)
    serials: list[FakeSerial] = []

    def serial_factory(**kwargs):
        fake = FakeSerial(**kwargs)
        serials.append(fake)
        return fake

    def service_factory(settings, port, **callbacks):
        return ServerService(
            settings,
            port,
            serial_factory=serial_factory,
            listen_host="127.0.0.1",
            **callbacks,
        )

    config = Config(serial_port="COM_TEST", listen_port=free_port())
    tab = ServerTab(
        config,
        port_provider=lambda: [
            SerialPortInfo("COM_TEST", "测试用串口"),
            SerialPortInfo("COM5", "CNCA0"),
        ],
        service_factory=service_factory,
    )
    tab.show()
    pump()

    print("=" * 66)
    print("服务端 Tab 冒烟：真实 QApplication，串口用替身，TCP 走 127.0.0.1")
    print("=" * 66)

    if tab.port_combo.count() == 2:
        print(f"{OK} 串口下拉框有 {tab.port_combo.count()} 项")
    else:
        failures.append(f"串口下拉框项数不对：{tab.port_combo.count()}")

    if tab.selected_port() == "COM_TEST":
        print(f"{OK} 默认选中 {tab.selected_port()}")
    else:
        failures.append(f"默认选中的是 {tab.selected_port()!r}")

    print("\n[1] 启动服务")
    if not tab.start_service():
        failures.append("start_service() 返回 False")
    else:
        print(f"{OK} 启动成功，监听端口 {tab.service.bound_port}")

    print("\n[2] 状态行")
    print(f"     {tab.status_label.text()}")
    if "监听" in tab.status_label.text():
        print(f"{OK} 状态行显示了监听端口")
    else:
        failures.append("状态行没有监听端口")

    print("\n[3] 客户端连入")
    client = socket.create_connection(("127.0.0.1", tab.service.bound_port), timeout=2.0)
    client.settimeout(2.0)
    # 状态信号是排队投递的：等界面追上服务的状态，而不是等固定时长
    for _ in range(100):
        pump(20)
        if "客户端:127.0.0.1" in tab.status_label.text():
            break
    print(f"     {tab.status_label.text()}")
    if "客户端:127.0.0.1" in tab.status_label.text():
        print(f"{OK} 状态行显示了客户端地址")
    else:
        failures.append(f"状态行没有客户端地址：{tab.status_label.text()}")

    print("\n[4] 双向流量进入流量区")
    serials[-1].feed(b"\xaa\x55\x01\x02")
    client.sendall(b"\x0f\x3c")

    def log_text() -> str:
        tab.log_view.flush()
        return tab.log_view.toPlainText()

    # 跨线程信号是排队投递的，给事件循环几轮时间去消化，而不是死等一个固定时长
    for _ in range(100):
        pump(20)
        text = log_text()
        if Direction.SERIAL_TO_TCP.label in text and Direction.TCP_TO_SERIAL.label in text:
            break
    text = log_text()
    print(f"     流量区共 {len(text.splitlines())} 行")
    for line in text.splitlines()[:4]:
        print(f"     {line}")
    if Direction.SERIAL_TO_TCP.label in text and Direction.TCP_TO_SERIAL.label in text:
        print(f"{OK} 两个方向都出现在流量区")
    else:
        failures.append(f"流量区缺少方向：{text!r}")
    if "[" in text and "] " in text:
        print(f"{OK} 行首带时间戳")
    else:
        failures.append("流量行没有时间戳")

    print("\n[5] 停止服务")
    tab.stop_service()
    pump()
    if tab.service is None and serials[-1].closed >= 1:
        print(f"{OK} 服务已停止，串口已释放")
    else:
        failures.append("停止后串口没有释放")
    client.close()

    print("\n[6] 再启动一次（端口可重用）")
    if tab.start_service():
        print(f"{OK} 再次启动成功，监听 {tab.service.bound_port}")
        tab.stop_service()
        pump()
    else:
        failures.append("停止后无法再次启动")

    print("\n[7] 关闭清理")
    tab.shutdown()
    tab.close()
    pump()
    print(f"{OK} shutdown() 完成")

    print("\n" + "=" * 66)
    if failures:
        print(f"冒烟失败（{len(failures)} 项）：")
        for item in failures:
            print(f"{BAD} {item}")
        return 1
    print("冒烟通过：枚举、启停、客户端地址、双向流量、再次启动均正常")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
