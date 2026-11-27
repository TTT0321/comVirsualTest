"""日志视图：QPlainTextEdit + 环形行缓冲 + 50ms 批量追加。

非可视部分（合并、丢弃最旧行）放在 LogBuffer 里，widget 只是它的外壳，
因此批量与截断行为可以脱离 UI 单测。见 docs/spec-v6.md「日志视图」。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit

from remote_serial_tool.core.observer import Direction

DEFAULT_MAX_LINES = 50000
BATCH_INTERVAL_MS = 50

DIRECTION_COLORS = {
    Direction.SERIAL_TO_TCP: QColor("#3fb950"),
    Direction.TCP_TO_SERIAL: QColor("#4f8ef7"),
}


@dataclass(frozen=True)
class LogSegment:
    """一批同一方向的连续行。"""

    direction: Direction
    text: str


class LogBuffer:
    """按方向合并、按行数上限丢弃最旧的日志缓冲。线程安全性由调用方保证。"""

    def __init__(self, max_lines: int = DEFAULT_MAX_LINES) -> None:
        self._max_lines = max(1, int(max_lines))
        self._lines: deque[tuple[Direction, str]] = deque()
        self._dropped = 0

    @property
    def max_lines(self) -> int:
        return self._max_lines

    @property
    def pending_lines(self) -> int:
        return len(self._lines)

    @property
    def dropped_lines(self) -> int:
        """因超出上限而丢弃的行数（累计）。"""
        return self._dropped

    def append(self, direction: Direction, text: str) -> None:
        """追加一段文本。内嵌换行按行拆开，空行丢弃。"""
        for line in text.splitlines():
            if not line:
                continue
            self._lines.append((direction, line))
        self._trim()

    def _trim(self) -> None:
        while len(self._lines) > self._max_lines:
            self._lines.popleft()
            self._dropped += 1

    def take_batch(self) -> list[LogSegment]:
        """取走全部待显示的行，把连续同方向的行合并成一段。"""
        segments: list[LogSegment] = []
        current_direction: Direction | None = None
        current_lines: list[str] = []

        for direction, line in self._lines:
            if direction is not current_direction:
                if current_lines:
                    segments.append(LogSegment(current_direction, "\n".join(current_lines)))
                current_direction = direction
                current_lines = [line]
            else:
                current_lines.append(line)

        if current_lines:
            segments.append(LogSegment(current_direction, "\n".join(current_lines)))

        self._lines.clear()
        return segments

    def clear(self) -> None:
        self._lines.clear()


class LogView(QPlainTextEdit):
    """只读日志视图。worker 线程不得直接调用，跨线程请走 Qt 信号。"""

    def __init__(self, max_lines: int = DEFAULT_MAX_LINES, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_lines)
        self.setCenterOnScroll(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)

        self._buffer = LogBuffer(max_lines)
        self._formats = {
            direction: self._make_format(color)
            for direction, color in DIRECTION_COLORS.items()
        }

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(BATCH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self.flush)
        self._flush_timer.start()

    @staticmethod
    def _make_format(color: QColor) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(color)
        return fmt

    @property
    def buffer(self) -> LogBuffer:
        return self._buffer

    def append_line(self, direction: Direction, text: str) -> None:
        """排队一行。真正写入发生在 50ms 后的 flush()。

        只能在 GUI 线程调用。worker 线程要喂行必须走 Qt 信号
        （AutoConnection 跨线程时自动变 QueuedConnection），绝不直接碰 widget。
        """
        self._buffer.append(direction, text)

    def flush(self) -> None:
        """把队列里的行合并成一次文档编辑写入。

        用 QTextCursor 逐段插入是为了给不同方向套不同颜色，但整个过程包在
        cursor.beginEditBlock()/endEditBlock() 里，所以只触发一次重绘。
        """
        segments = self._buffer.take_batch()
        if not segments:
            return

        pinned = self._is_pinned_to_bottom()
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        for segment in segments:
            cursor.insertText(segment.text + "\n", self._formats[segment.direction])
        cursor.endEditBlock()

        if pinned:
            self._scroll_to_bottom()

    def clear_log(self) -> None:
        self._buffer.clear()
        self.clear()

    def set_max_lines(self, max_lines: int) -> None:
        """改变行数上限。已排队但未显示的行按新上限重新截断，不静默丢失。"""
        pending = self._buffer.take_batch()
        self._buffer = LogBuffer(max_lines)
        self.setMaximumBlockCount(max_lines)
        for segment in pending:
            self._buffer.append(segment.direction, segment.text)

    def _is_pinned_to_bottom(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum()

    def _scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())
