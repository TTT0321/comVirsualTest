"""日志视图：QPlainTextEdit + 环形行缓冲 + 50ms 批量追加。

非可视部分（合并、丢弃最旧行、显示模式与方向开关）放在 LogBuffer /
TrafficDisplay 里，widget 只是它的外壳，因此批量与截断行为可以脱离 UI
单测。见 docs/spec-v6.md「日志视图」。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit

from remote_serial_tool.core.observer import (
    Direction,
    DisplayMode,
    TrafficDisplay,
)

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

    def restore_dropped(self, dropped: int) -> None:
        """接回改上限之前已经累计的丢弃数。

        新建一个 LogBuffer 会把计数清零，而「一共丢了多少行」是跨上限
        调整的累计事实——清零会让用户以为一行都没丢过。
        """
        self._dropped = max(0, int(dropped))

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
    """只读日志视图。worker 线程不得直接调用，跨线程请走 Qt 信号。

    显示模式与方向开关都在 `display` 上：关掉某个方向后，那个方向的
    流量既不上屏也不进保存的日志——用户关掉它就是为了不看它。
    """

    def __init__(
        self,
        max_lines: int = DEFAULT_MAX_LINES,
        parent=None,
        *,
        display: TrafficDisplay | None = None,
    ) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_lines)
        self.setCenterOnScroll(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)

        self._buffer = LogBuffer(max_lines)
        self.display = display if display is not None else TrafficDisplay()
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

    @property
    def display_mode(self) -> DisplayMode:
        return self.display.mode

    def set_display_mode(self, mode: DisplayMode) -> None:
        """切换字节的显示模式。只影响之后的流量，已显示的行不重排。"""
        self.display.mode = mode

    def set_direction_shown(self, direction: Direction, shown: bool) -> None:
        """单独开关某个方向的流量显示。"""
        self.display.set_shown(direction, shown)

    def append_traffic(self, direction: Direction, timestamp: float, data: bytes) -> None:
        """按当前显示设置排队一段流量；该方向被关掉时整段丢掉。"""
        line = self.display.format(direction, timestamp, data)
        if line is not None:
            self.append_line(direction, line)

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

    def traffic_text(self) -> str:
        """当前流量区的全部文本，供「保存日志」写文件。

        先 flush 一次：50ms 批量窗口里还没上屏的行也是用户看到的流量，
        保存时不该丢掉最后几十毫秒。
        """
        self.flush()
        return self.toPlainText()

    def set_max_lines(self, max_lines: int) -> None:
        """改变行数上限。

        已排队但未显示的行按新上限重新截断，不静默丢失；已累计的丢弃
        计数一并保留——它是「这个会话一共丢了多少行」的累计事实，改一次
        上限不该把它清零。
        """
        pending = self._buffer.take_batch()
        dropped = self._buffer.dropped_lines
        self._buffer = LogBuffer(max_lines)
        self._buffer.restore_dropped(dropped)
        self.setMaximumBlockCount(max_lines)
        for segment in pending:
            self._buffer.append(segment.direction, segment.text)

    def _is_pinned_to_bottom(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum()

    def _scroll_to_bottom(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())
