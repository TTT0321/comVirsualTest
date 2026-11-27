"""注入面板：向隧道或虚拟串口写入字节。

两种目标的行为**必须**真的不同，这是本面板的全部意义（见 GLOSSARY
「注入」与 spec「注入」）：

- **隧道**：交给 `ClientService.inject(TUNNEL, ...)`，写 B 侧 TCP。字节不
  经过虚拟串口，因此第三方程序看不到，适合探测驱动板响应。
- **虚拟串口**：交给 `ClientService.inject(SERIAL, ...)`，写 A 侧，也就是
  工具占用的那一端。对端由第三方程序持有，因此它会读到这些字节。

内容构造（ASCII/HEX、追加换行、非法输入报错）在 `core/injection.py`，
这里只做装配：收集界面输入、驱动发送、定时重复、展示计数。

线程边界：发送发生在 GUI 线程（按钮或 QTimer 的槽），因此这里可以直接
更新计数与状态文字；只有 RX 计数来自隧道中继线程，由 `ClientTab` 经 Qt
信号转交。定时重复用 `QTimer`，不用线程（spec 明确要求）。

widget 的可测部分被拆到 `InjectionSender` 与 `ManualRepeatTimer` 之外的
接口上，因此发送与重复的**行为**可以脱离 QApplication 单测。
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from remote_serial_tool.core.injection import (
    InjectionCounters,
    InjectionError,
    InjectionFormat,
    InjectionFormatError,
    InjectionTarget,
    parse_injection,
)
from remote_serial_tool.core.observer import Direction

logger = logging.getLogger(__name__)

# 定时发送的间隔上下限（毫秒）。下限不能是 0：0 的 QTimer 会尽可能快地
# 空转，把串口和 CPU 一起打死。
MIN_INTERVAL_MS = 10
DEFAULT_INTERVAL_MS = 1000
MAX_INTERVAL_MS = 600_000

# 发送失败时状态文字停留的配色
ERROR_COLOR = "#d29922"
OK_COLOR = "#3b9490"


class ManualRepeatTimer:
    """手动驱动的重复定时器，测试用它替掉 QTimer。

    只实现 `InjectionSender` 用到的那几个操作：设置间隔、启停、以及由
    测试调用的 `tick()`。真实实现见 `QtRepeatTimer`。
    """

    def __init__(self) -> None:
        self.intervals: list[int] = []
        self.start_calls = 0
        self.stop_calls = 0
        self._callback: Callable[[], None] | None = None
        self._active = False

    @property
    def is_active(self) -> bool:
        return self._active

    def set_interval(self, milliseconds: int) -> None:
        self.intervals.append(int(milliseconds))

    def start(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self.start_calls += 1
        self._active = True

    def stop(self) -> None:
        self.stop_calls += 1
        self._active = False

    def tick(self) -> None:
        """模拟一次到期。只在活动状态下回调，与真实定时器一致。"""
        if self._active and self._callback is not None:
            self._callback()


class QtRepeatTimer:
    """真实的重复定时器：一个 QTimer，到期就调用回调。

    间隔在 `start()` 里设置——QTimer 的 interval 是创建时的属性，但每次
    重开都要按当前输入框的值重新设，否则改了间隔要重连一次才生效。
    """

    def __init__(self, parent: QObject | None = None) -> None:
        self._timer = QTimer(parent)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._callback: Callable[[], None] | None = None
        self._timer.timeout.connect(self._on_timeout)

    @property
    def is_active(self) -> bool:
        return self._timer.isActive()

    def set_interval(self, milliseconds: int) -> None:
        self._timer.setInterval(int(milliseconds))

    def start(self, callback: Callable[[], None]) -> None:
        """开始重复。回调只连一次，重开时换掉目标函数即可。

        每次 start 都 connect 会让同一个回调被触发多次；先 disconnect
        再 connect 又会打出 libpyside 的「Failed to disconnect」警告。
        固定连一个转发槽是两边都干净的做法。
        """
        self._callback = callback
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _on_timeout(self) -> None:
        if self._callback is not None:
            self._callback()


class InjectionSender:
    """注入的发送逻辑：解析、写出去、报结果、跑定时重复。

    不碰任何 widget，因此可以脱离 QApplication 测。`service_provider` 是
    取当前 `ClientService` 的接缝——连接与断开由 `ClientTab` 管，发送时
    才去取，避免这里持有一个会过期的引用。
    """

    def __init__(
        self,
        *,
        service_provider: Callable[[], object | None],
        timer_factory: Callable[[], object] | None = None,
        on_message: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_repeat_changed: Callable[[bool], None] | None = None,
        counters: InjectionCounters | None = None,
    ) -> None:
        self._service_provider = service_provider
        self._timer_factory = timer_factory or QtRepeatTimer
        self._on_message = on_message
        self._on_error = on_error
        self._on_repeat_changed = on_repeat_changed
        self.counters = counters if counters is not None else InjectionCounters()

        self._timer = self._timer_factory()
        self._payload: bytes | None = None
        self._target: InjectionTarget = InjectionTarget.TUNNEL
        self._repeating = False

    # ---- 观察 ----

    @property
    def sent_bytes(self) -> int:
        """本次会话注入出去的字节总数（两个目标合计）。"""
        return self.counters.sent_total

    @property
    def is_repeating(self) -> bool:
        return self._repeating

    # ---- 单次 ----

    def send_once(
        self,
        *,
        text: str,
        fmt: InjectionFormat,
        target: InjectionTarget,
        append_newline: bool = False,
    ) -> bool:
        """解析并发送一次。成功返回 True；失败会留下一条消息。"""
        try:
            payload = parse_injection(text, fmt, append_newline=append_newline)
        except InjectionFormatError as exc:
            self._error(str(exc))
            return False

        if not payload:
            self._error("注入内容为空，没有可发送的字节。")
            return False

        return self._write(payload, target)

    # ---- 定时重复 ----

    def start_repeat(
        self,
        *,
        interval_ms: int,
        text: str,
        fmt: InjectionFormat,
        target: InjectionTarget,
        append_newline: bool = False,
    ) -> bool:
        """开始按间隔重复发送。首包立刻发出，之后每满一个间隔再发一次。

        内容在开始时解析一次并记住：定时任务跑起来之后，用户改输入框不该
        悄悄改变已经发出的命令序列。内容不合法就根本不启动——每秒报一次
        同样的错只会刷屏。
        """
        try:
            payload = parse_injection(text, fmt, append_newline=append_newline)
        except InjectionFormatError as exc:
            self._error(str(exc))
            return False

        if not payload:
            self._error("注入内容为空，没有可发送的字节。")
            return False

        # 重开之前先停掉上一个，否则两个定时器会叠加成双倍频率
        self.cancel_repeat()

        self._payload = payload
        self._target = _coerce_target(target)
        interval = max(MIN_INTERVAL_MS, int(interval_ms))
        self._timer.set_interval(interval)
        self._timer.start(self._on_tick)
        self._repeating = True
        self._repeat_changed(True)

        self._on_tick()
        return True

    def cancel_repeat(self) -> None:
        """停掉定时重复。可重复调用。"""
        self._timer.stop()
        if self._repeating:
            self._repeating = False
            self._repeat_changed(False)
        self._payload = None

    # ---- RX 计数 ----

    def record_received(self, direction: Direction, size: int) -> None:
        """把隧道旁观的流量记进 RX 计数。由界面在 GUI 线程调用。"""
        self.counters.record_received(direction, size)

    # ---- 内部 ----

    def _on_tick(self) -> None:
        payload = self._payload
        if payload is None:
            self.cancel_repeat()
            return
        if not self._write(payload, self._target):
            # 写不出去（没连接、正在重连）时停下来：继续每秒失败没有意义
            self.cancel_repeat()

    def _write(self, payload: bytes, target: InjectionTarget) -> bool:
        service = self._service_provider()
        if service is None:
            self._error("尚未连接，无法注入。请先连接服务端。")
            return False
        try:
            written = service.inject(target, payload)
        except InjectionError as exc:
            self._error(str(exc))
            return False
        except Exception as exc:  # 兜底：绝不让异常穿透到 Qt 事件循环
            logger.exception("注入时出现未预期的错误")
            self._error(f"注入失败：{exc}")
            return False

        self.counters.record_sent(target, written)
        self._message(f"已注入 {written} 字节到{target.label}")
        return True

    def _message(self, text: str) -> None:
        if self._on_message is not None:
            self._on_message(text)

    def _error(self, text: str) -> None:
        """一条面向用户的失败说明。与成功消息分开，界面用不同颜色显示。"""
        if self._on_error is not None:
            self._on_error(text)
        elif self._on_message is not None:
            self._on_message(text)

    def _repeat_changed(self, repeating: bool) -> None:
        if self._on_repeat_changed is not None:
            self._on_repeat_changed(repeating)


def _coerce_target(target: InjectionTarget | str) -> InjectionTarget:
    return target if isinstance(target, InjectionTarget) else InjectionTarget(target)


def format_counters(
    *,
    tunnel_tx: int,
    tunnel_rx: int,
    serial_tx: int,
    serial_rx: int,
) -> str:
    """计数行：两个目标各自的收发字节数。

    两个目标分开显示而不是只给一个总数——「发到隧道的东西第三方程序看不到」
    正是用户要确认的事，合计在一起就看不出来了。
    """
    return (
        f"注入  隧道 发:{tunnel_tx} 收:{tunnel_rx}"
        f"    虚拟串口 发:{serial_tx} 收:{serial_rx}"
    )


class InjectPanel(QGroupBox):
    """注入面板：模式、目标、内容、定时重复、计数。

    发送失败只写进面板自己的状态行，不弹模态框——定时重复时每秒弹一个框
    会让人没法操作。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service_provider: Callable[[], object | None] | None = None,
        timer_factory: Callable[[], object] | None = None,
    ) -> None:
        super().__init__("注入", parent)
        self._service_provider = service_provider or (lambda: None)
        self._timer_factory = timer_factory

        self.sender = InjectionSender(
            service_provider=self._service_provider,
            timer_factory=self._timer_factory,
            on_message=self._on_message,
            on_error=self._on_error,
            on_repeat_changed=self._on_repeat_changed,
        )

        self._build_ui()
        self._sync_mode_ui()
        self._refresh_counters()

    # ---- 构造 ----

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel("模式:", self))

        self.ascii_radio = QRadioButton("ASCII", self)
        self.ascii_radio.setChecked(True)
        self.ascii_radio.toggled.connect(self._sync_mode_ui)
        top.addWidget(self.ascii_radio)

        self.hex_radio = QRadioButton("HEX", self)
        self.hex_radio.toggled.connect(self._sync_mode_ui)
        top.addWidget(self.hex_radio)

        top.addSpacing(16)
        top.addWidget(QLabel("目标:", self))
        self.target_combo = QComboBox(self)
        for target in InjectionTarget:
            self.target_combo.addItem(target.label, target.value)
        top.addWidget(self.target_combo)
        top.addStretch(1)
        layout.addLayout(top)

        # 多行编辑器而不是单行输入框：HEX 串经常按行分组贴进来，单行框
        # 会把换行吃掉，用户就无从确认自己贴的内容对不对。
        self.payload_edit = QPlainTextEdit(self)
        self.payload_edit.setTabChangesFocus(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.payload_edit.setFont(mono)
        self.payload_edit.setFixedHeight(self.payload_edit.fontMetrics().height() * 3)
        self.payload_edit.setPlaceholderText(
            "ASCII: 直接输入命令；HEX: 十六进制字节，空格与换行会被忽略"
        )
        # 回车在编辑器里是换行，发送用 Ctrl+Enter——注入内容经常是多行的
        send_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.payload_edit)
        send_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        send_shortcut.activated.connect(self.send_once)
        layout.addWidget(self.payload_edit)

        options = QHBoxLayout()
        self.newline_check = QCheckBox("追加换行 (CRLF)", self)
        options.addWidget(self.newline_check)

        self.repeat_check = QCheckBox("定时发送", self)
        self.repeat_check.toggled.connect(self._on_repeat_toggled)
        options.addWidget(self.repeat_check)

        options.addWidget(QLabel("间隔:", self))
        self.interval_spin = QSpinBox(self)
        self.interval_spin.setRange(MIN_INTERVAL_MS, MAX_INTERVAL_MS)
        self.interval_spin.setSingleStep(100)
        self.interval_spin.setValue(DEFAULT_INTERVAL_MS)
        self.interval_spin.setSuffix(" ms")
        options.addWidget(self.interval_spin)
        options.addStretch(1)

        self.send_button = QPushButton("发送", self)
        self.send_button.clicked.connect(self.send_once)
        options.addWidget(self.send_button)

        self.clear_button = QPushButton("清空", self)
        self.clear_button.clicked.connect(self.clear)
        options.addWidget(self.clear_button)
        layout.addLayout(options)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.status_label)

        self.counters_label = QLabel("", self)
        self.counters_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.counters_label)

    # ---- 界面取值 ----

    @property
    def fmt(self) -> InjectionFormat:
        return InjectionFormat.HEX if self.hex_radio.isChecked() else InjectionFormat.ASCII

    @property
    def target(self) -> InjectionTarget:
        data = self.target_combo.currentData()
        try:
            return InjectionTarget(data)
        except ValueError:
            return InjectionTarget.TUNNEL

    @property
    def append_newline(self) -> bool:
        return self.newline_check.isChecked()

    def payload_text(self) -> str:
        """输入框里的原始文本。多行编辑器用 toPlainText()，单行的是 text()。"""
        return self.payload_edit.toPlainText()

    # ---- 动作 ----

    def send_once(self) -> bool:
        """按当前界面状态发送一次。"""
        return self.sender.send_once(
            text=self.payload_text(),
            fmt=self.fmt,
            target=self.target,
            append_newline=self.append_newline,
        )

    def clear(self) -> None:
        self.payload_edit.clear()

    def cancel_repeat(self) -> None:
        self.repeat_check.setChecked(False)

    def set_enabled_for_connection(self, connected: bool) -> None:
        """连接与否只影响发送能力；输入内容仍可编辑，方便提前准备命令。"""
        self.send_button.setEnabled(connected)
        self.repeat_check.setEnabled(connected)
        if not connected:
            self.cancel_repeat()

    # ---- 计数 ----

    def record_traffic(self, direction: Direction, data: bytes) -> None:
        """把旁观到的一段流量记进 RX。由界面在 GUI 线程调用。"""
        self.sender.record_received(direction, len(data))
        self._refresh_counters()

    def reset_counters(self) -> None:
        self.sender.counters.reset()
        self._refresh_counters()

    def counters_text(self) -> str:
        counters = self.sender.counters
        return format_counters(
            tunnel_tx=counters.sent(InjectionTarget.TUNNEL),
            tunnel_rx=counters.received(InjectionTarget.TUNNEL),
            serial_tx=counters.sent(InjectionTarget.SERIAL),
            serial_rx=counters.received(InjectionTarget.SERIAL),
        )

    def _refresh_counters(self) -> None:
        self.counters_label.setText(self.counters_text())

    # ---- 槽 ----

    def _sync_mode_ui(self) -> None:
        """HEX 模式下「追加换行」无意义，灰掉以免误导。"""
        ascii_mode = self.ascii_radio.isChecked()
        self.newline_check.setEnabled(ascii_mode)
        self.payload_edit.setPlaceholderText(
            "输入命令文本，Ctrl+Enter 发送"
            if ascii_mode
            else "输入十六进制字节，例如 01 02 FF；空格与换行会被忽略"
        )

    def _on_repeat_toggled(self, checked: bool) -> None:
        if checked:
            started = self.sender.start_repeat(
                interval_ms=self.interval_spin.value(),
                text=self.payload_text(),
                fmt=self.fmt,
                target=self.target,
                append_newline=self.append_newline,
            )
            if not started:
                # 内容不合法：把勾去掉，别留一个看着在跑其实没跑的开关
                self.repeat_check.blockSignals(True)
                self.repeat_check.setChecked(False)
                self.repeat_check.blockSignals(False)
        else:
            self.sender.cancel_repeat()

    def _on_repeat_changed(self, repeating: bool) -> None:
        """发送逻辑自己停掉定时任务时，勾选框要跟着复位。"""
        if self.repeat_check.isChecked() != repeating:
            self.repeat_check.blockSignals(True)
            self.repeat_check.setChecked(repeating)
            self.repeat_check.blockSignals(False)
        self._refresh_counters()

    def _on_message(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {OK_COLOR};")
        self._refresh_counters()

    def _on_error(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {ERROR_COLOR};")
        self._refresh_counters()

    def shutdown(self) -> None:
        """窗口关闭时停掉定时器，不留孤儿。"""
        self.sender.cancel_repeat()
