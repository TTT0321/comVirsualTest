"""隧道两侧的字节计数。"""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TunnelStats:
    """某一刻的计数快照。

    a_to_b 是虚拟串口侧流向网络侧的字节数，b_to_a 反之。
    """

    a_to_b_bytes: int = 0
    b_to_a_bytes: int = 0
    a_to_b_chunks: int = 0
    b_to_a_chunks: int = 0
    reconnects: int = 0

    @property
    def total_bytes(self) -> int:
        return self.a_to_b_bytes + self.b_to_a_bytes


class StatsCounter:
    """线程安全地累加两侧流量。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._a_to_b_bytes = 0
        self._b_to_a_bytes = 0
        self._a_to_b_chunks = 0
        self._b_to_a_chunks = 0
        self._reconnects = 0

    def record(self, a_to_b: bool, size: int) -> None:
        with self._lock:
            if a_to_b:
                self._a_to_b_bytes += size
                self._a_to_b_chunks += 1
            else:
                self._b_to_a_bytes += size
                self._b_to_a_chunks += 1

    def record_reconnect(self) -> None:
        with self._lock:
            self._reconnects += 1

    def snapshot(self) -> TunnelStats:
        with self._lock:
            return TunnelStats(
                a_to_b_bytes=self._a_to_b_bytes,
                b_to_a_bytes=self._b_to_a_bytes,
                a_to_b_chunks=self._a_to_b_chunks,
                b_to_a_chunks=self._b_to_a_chunks,
                reconnects=self._reconnects,
            )

    def reset(self) -> None:
        with self._lock:
            self._a_to_b_bytes = 0
            self._b_to_a_bytes = 0
            self._a_to_b_chunks = 0
            self._b_to_a_chunks = 0
            self._reconnects = 0
