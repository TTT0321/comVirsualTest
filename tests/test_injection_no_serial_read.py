"""注入不得在串口上引入 read(n) —— HHD 虚拟串口的已知死锁陷阱。

本机 HHD 虚拟串口不兑现 COMMTIMEOUTS：pyserial 的 `read(size)` 在缓冲区
不足 size 字节时会永久阻塞。`serial_transport.py` 因此只按 in_waiting 精确
读。注入只**写**，本来就不该有读；这条测试守住「将来有人为了取回应而在
注入路径上加一个 read」这种改动。
"""

from __future__ import annotations

import inspect

from remote_serial_tool.core import client_service, injection, tunnel
from remote_serial_tool.ui import inject_panel


def _source(module) -> str:
    return inspect.getsource(module)


def test_the_injection_modules_never_call_serial_read():
    for module in (injection, inject_panel):
        source = _source(module)
        assert ".read(" not in source, f"{module.__name__} 里出现了 read()"
        assert "in_waiting" not in source, f"{module.__name__} 里出现了串口读逻辑"


def test_the_client_service_injection_path_only_writes():
    """ClientService 的注入分支只该调用 write，不该出现 read。"""
    source = _source(client_service)
    start = source.index("def inject(")
    end = source.index("def _open_serial(")
    body = source[start:end]

    assert ".write(" in body
    assert ".read(" not in body


def test_the_tunnel_write_to_b_only_writes():
    source = _source(tunnel)
    start = source.index("def write_to_b(")
    end = source.index("def _set_state(")
    body = source[start:end]

    assert ".write(" in body
    assert ".read(" not in body
