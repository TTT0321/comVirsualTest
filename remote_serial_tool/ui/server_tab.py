"""服务端 Tab（实验室电脑）：选物理串口、配串口参数、监听 TCP、旁观流量。

线程边界：worker 线程绝不碰 widget。ServerService 的回调可能来自 accept
线程、串口读线程或隧道中继线程，因此它们一律先转成 Qt 信号（AutoConnection
跨线程时自动变 QueuedConnection），槽函数再动界面。

界面只做装配与展示：打开串口、监听、中继都在 core 里，能脱离 Qt 测试。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from remote_serial_tool.config import Config
from remote_serial_tool.core.logfile import default_log_name, write_log
from remote_serial_tool.core.observer import Direction, DisplayMode
from remote_serial_tool.core.serial_ports import (
    BAUDRATES,
    BYTESIZES,
    PARITIES,
    STOPBITS,
    SerialPortError,
    SerialPortInfo,
    SerialSettings,
    enumerate_ports,
    parity_from_config,
    parity_to_config,
    stopbits_from_config,
    stopbits_to_config,
)
from remote_serial_tool.core.server_service import ServerService
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tcp_listener import TcpListenError
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.ui.dialogs import warn_nonmodal
from remote_serial_tool.ui.log_view import LogView
from remote_serial_tool.ui.server_status import status_line

logger = logging.getLogger(__name__)

# 状态栏刷新间隔。计数器与状态都不必每帧更新。
STATUS_INTERVAL_MS = 200


class _ServerSignals(QObject):
    """把 worker 线程的回调搬到 GUI 线程的信号载体。"""

    traffic = Signal(object, float, bytes)  # (Direction, timestamp, data)
    state = Signal(object, object)  # (旧 TunnelState, 新 TunnelState)
    peer = Signal(str)


class ServerTab(QWidget):
    """服务端角色的界面。"""

    def __init__(
        self,
        config: Config,
        parent=None,
        *,
        port_provider=None,
        service_factory=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._port_provider = port_provider or enumerate_ports
        self._service_factory = service_factory or self._default_service_factory
        self._service: ServerService | None = None

        self._signals = _ServerSignals(self)
        self._signals.traffic.connect(self._on_traffic)
        self._signals.state.connect(self._on_state)
        self._signals.peer.connect(self._on_peer)

        self._build_ui()
        self._load_config()
        self.refresh_ports()
        self._update_status(TunnelState.IDLE)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_INTERVAL_MS)
        self._status_timer.timeout.connect(self._refresh_counters)
        self._status_timer.start()

    # ---- 装配 ----

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        # 顶部留够 QGroupBox 标题的高度（字体高 15px），否则第一个标题会被
        # 窗口边缘切掉一条
        outer.setContentsMargins(8, 18, 8, 8)
        outer.setSpacing(8)

        config_box = QGroupBox("服务端配置", self)
        form = QFormLayout(config_box)

        port_row = QHBoxLayout()
        self.port_combo = QComboBox(config_box)
        self.port_combo.setMinimumContentsLength(24)
        self.refresh_button = QPushButton("刷新", config_box)
        self.refresh_button.clicked.connect(self.refresh_ports)
        port_row.addWidget(self.port_combo, 1)
        port_row.addWidget(self.refresh_button)
        form.addRow("物理串口:", port_row)

        params_row = QHBoxLayout()
        self.baud_combo = QComboBox(config_box)
        for baud in BAUDRATES:
            self.baud_combo.addItem(str(baud), baud)
        self.baud_combo.setEditable(True)
        self.bytesize_combo = QComboBox(config_box)
        for size in BYTESIZES:
            self.bytesize_combo.addItem(str(size), size)
        self.parity_combo = QComboBox(config_box)
        for name in PARITIES:
            self.parity_combo.addItem(name, name)
        self.stopbits_combo = QComboBox(config_box)
        for name in STOPBITS:
            self.stopbits_combo.addItem(name, name)
        for label, widget in (
            ("波特率:", self.baud_combo),
            ("数据位:", self.bytesize_combo),
            ("校验:", self.parity_combo),
            ("停止位:", self.stopbits_combo),
        ):
            params_row.addWidget(QLabel(label, config_box))
            params_row.addWidget(widget)
        params_row.addStretch(1)
        form.addRow("串口参数:", params_row)

        listen_row = QHBoxLayout()
        self.listen_port_spin = QSpinBox(config_box)
        self.listen_port_spin.setRange(1, 65535)
        self.listen_port_spin.setValue(8888)
        listen_row.addWidget(self.listen_port_spin)
        listen_row.addStretch(1)
        form.addRow("TCP 监听端口:", listen_row)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("启动服务", config_box)
        self.start_button.clicked.connect(self.start_service)
        self.stop_button = QPushButton("停止服务", config_box)
        self.stop_button.clicked.connect(self.stop_service)
        self.stop_button.setEnabled(False)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addStretch(1)
        form.addRow("", buttons)

        self.status_label = QLabel(config_box)
        form.addRow("状态:", self.status_label)

        outer.addWidget(config_box)

        traffic_box = QGroupBox("流量", self)
        traffic_layout = QVBoxLayout(traffic_box)
        self.log_view = LogView(self.config.max_log_lines, traffic_box)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono)
        traffic_layout.addWidget(self.log_view, 1)

        traffic_layout.addLayout(self._build_display_row(traffic_box))

        log_row = QHBoxLayout()
        log_row.addWidget(QLabel("行数上限:", traffic_box))
        self.max_lines_spin = QSpinBox(traffic_box)
        self.max_lines_spin.setRange(100, 1_000_000)
        self.max_lines_spin.setSingleStep(1000)
        self.max_lines_spin.setValue(self.config.max_log_lines)
        self.max_lines_spin.valueChanged.connect(self._on_max_lines_changed)
        log_row.addWidget(self.max_lines_spin)
        self.clear_button = QPushButton("清空", traffic_box)
        self.clear_button.clicked.connect(self.log_view.clear_log)
        log_row.addWidget(self.clear_button)
        self.save_button = QPushButton("保存日志", traffic_box)
        self.save_button.clicked.connect(self.save_log)
        log_row.addWidget(self.save_button)
        log_row.addStretch(1)
        traffic_layout.addLayout(log_row)

        outer.addWidget(traffic_box, 1)

    def _build_display_row(self, parent: QWidget) -> QHBoxLayout:
        """显示模式下拉框 + 两个方向的显示开关（spec 用户故事 19、20）。"""
        row = QHBoxLayout()
        row.addWidget(QLabel("显示模式:", parent))
        self.mode_combo = QComboBox(parent)
        for mode in DisplayMode:
            self.mode_combo.addItem(mode.label, mode)
        self.mode_combo.setCurrentIndex(
            self.mode_combo.findData(self.log_view.display_mode)
        )
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        row.addWidget(self.mode_combo)

        self.show_serial_check = QCheckBox(Direction.SERIAL_TO_TCP.label, parent)
        self.show_serial_check.setChecked(True)
        self.show_serial_check.toggled.connect(self._on_direction_toggled)
        row.addWidget(self.show_serial_check)

        self.show_tcp_check = QCheckBox(Direction.TCP_TO_SERIAL.label, parent)
        self.show_tcp_check.setChecked(True)
        self.show_tcp_check.toggled.connect(self._on_direction_toggled)
        row.addWidget(self.show_tcp_check)

        row.addStretch(1)
        return row

    def _default_service_factory(
        self,
        settings: SerialSettings,
        listen_port: int,
        **callbacks,
    ) -> ServerService:
        return ServerService(settings, listen_port, **callbacks)

    # ---- 配置 ----

    def _load_config(self) -> None:
        self.listen_port_spin.setValue(int(self.config.listen_port))
        self._select_data(self.baud_combo, int(self.config.baudrate), editable=True)
        self._select_data(self.bytesize_combo, int(self.config.bytesize))
        self.parity_combo.setCurrentIndex(
            max(0, self.parity_combo.findData(parity_from_config(self.config.parity)))
        )
        self.stopbits_combo.setCurrentIndex(
            max(0, self.stopbits_combo.findData(stopbits_from_config(self.config.stopbits)))
        )

    def _save_config(self, settings: SerialSettings, listen_port: int) -> None:
        self.config.serial_port = settings.device
        self.config.baudrate = settings.baudrate
        self.config.bytesize = settings.bytesize
        self.config.parity = parity_to_config(settings.parity)
        self.config.stopbits = int(stopbits_to_config(settings.stopbits))
        self.config.listen_port = listen_port
        self.config.save()

    @staticmethod
    def _select_data(combo: QComboBox, value: object, *, editable: bool = False) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)
        elif editable:
            combo.setEditText(str(value))

    # ---- 串口枚举 ----

    def refresh_ports(self) -> None:
        """重新枚举系统串口，尽量保留当前选择。

        刷新是只读操作，运行中也能点。但运行中不能把正在用的串口换掉：
        枚举结果里没有它时，把原来那个补回列表并保持选中，否则用户会看到
        下拉框悄悄跳到别的端口，而服务其实还在用旧的。
        """
        previous = self.selected_port()
        ports: list[SerialPortInfo] = list(self._port_provider())
        devices = {info.device for info in ports}

        wanted = previous or self.config.serial_port
        # 运行中且原端口已不在枚举结果里：补回列表，避免静默换端口
        if self.is_running and wanted and wanted not in devices:
            ports.insert(0, SerialPortInfo(device=wanted, description="（使用中）"))
            devices.add(wanted)

        self.port_combo.clear()
        for info in ports:
            self.port_combo.addItem(str(info), info.device)

        if wanted:
            index = self.port_combo.findData(wanted)
            if index >= 0:
                self.port_combo.setCurrentIndex(index)
        if not ports:
            self.port_combo.addItem("（未发现串口）", "")
            self.port_combo.setCurrentIndex(0)

    def selected_port(self) -> str:
        data = self.port_combo.currentData()
        return str(data) if data else ""

    def current_settings(self) -> SerialSettings:
        """把界面上的选择读成 SerialSettings。串口未选时抛 ValueError。"""
        device = self.selected_port()
        if not device:
            raise ValueError("请先选择一个物理串口")
        return SerialSettings(
            device=device,
            baudrate=int(self.baud_combo.currentData() or self.baud_combo.currentText()),
            bytesize=int(self.bytesize_combo.currentData() or 8),
            parity=str(self.parity_combo.currentData() or "None"),
            stopbits=str(self.stopbits_combo.currentData() or "1"),
        )

    # ---- 启停 ----

    def start_service(self) -> bool:
        """启动服务。成功返回 True；任何失败都以对话框说明，不抛给 Qt。"""
        if self._service is not None:
            return True
        try:
            settings = self.current_settings()
        except ValueError as exc:
            self._warn("无法启动", str(exc))
            return False

        port = int(self.listen_port_spin.value())
        service = self._service_factory(
            settings,
            port,
            on_state=self._signals.state.emit,
            on_traffic=self._signals.traffic.emit,
            on_peer=self._signals.peer.emit,
        )
        try:
            service.start()
        except SerialPortError as exc:
            self._warn("串口无法打开", str(exc))
            return False
        except TcpListenError as exc:
            self._warn("TCP 端口无法监听", str(exc))
            return False
        except Exception as exc:  # 兜底：绝不让异常穿透到 Qt 事件循环
            logger.exception("启动服务时出现未预期的错误")
            self._warn("无法启动", f"启动服务失败：{exc}")
            return False

        self._service = service
        self._save_config(settings, port)
        self._set_running_ui(True)
        self._update_status(service.state)
        return True

    def stop_service(self) -> None:
        """停止服务并释放串口与 socket。"""
        service = self._service
        self._service = None
        if service is not None:
            try:
                service.stop()
            except Exception:
                logger.exception("停止服务时出错")
        self._set_running_ui(False)
        self._update_status(TunnelState.IDLE)

    @property
    def service(self) -> ServerService | None:
        return self._service

    @property
    def is_running(self) -> bool:
        return self._service is not None

    def _set_running_ui(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        # 刷新始终可用：枚举是只读的，运行中也可能想看看有没有插新串口。
        # 真正该禁的是「换掉正在用的那个串口」——那由下面的下拉框负责。
        for widget in (
            self.port_combo,
            self.baud_combo,
            self.bytesize_combo,
            self.parity_combo,
            self.stopbits_combo,
            self.listen_port_spin,
        ):
            widget.setEnabled(not running)

    # ---- 来自 worker 线程的信号槽 ----

    def _on_traffic(self, direction: Direction, timestamp: float, data: bytes) -> None:
        self.log_view.append_traffic(direction, timestamp, data)

    def _on_state(self, old: TunnelState, new: TunnelState) -> None:
        self._update_status(new)

    def _on_peer(self, peer: str) -> None:
        self._update_status(self._service.state if self._service else TunnelState.IDLE)

    def _on_max_lines_changed(self, value: int) -> None:
        self.config.max_log_lines = int(value)
        self.log_view.set_max_lines(int(value))

    def _on_mode_changed(self, index: int) -> None:
        mode = self.mode_combo.itemData(index)
        if mode is not None:
            self.log_view.set_display_mode(mode)

    def _on_direction_toggled(self, _checked: bool) -> None:
        self.log_view.set_direction_shown(
            Direction.SERIAL_TO_TCP, self.show_serial_check.isChecked()
        )
        self.log_view.set_direction_shown(
            Direction.TCP_TO_SERIAL, self.show_tcp_check.isChecked()
        )

    # ---- 保存日志 ----

    def save_log(self) -> None:
        """把流量区的内容写到一个文件（spec 用户故事 21）。

        先 flush 再取文本，50ms 批量窗口里的行也算数。用户取消对话框时
        什么也不做——取消不是失败，不该弹错误。
        """
        text = self.log_view.traffic_text()
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存流量日志",
            str(Path.home() / default_log_name()),
            "文本文件 (*.txt);;所有文件 (*)",
        )
        if not path:
            return
        try:
            written = write_log(path, text)
        except OSError as exc:
            self._warn("保存日志失败", f"无法写入 {path}：{exc}")
            return
        self._set_status_message(f"已保存日志到 {written}")

    def _set_status_message(self, message: str) -> None:
        """把一句话放到状态行上，不改变状态词与配色。"""
        line = status_line(
            self._service.state if self._service is not None else TunnelState.IDLE,
            port=self._service.bound_port if self._service is not None else 0,
            stats=self._service.stats() if self._service is not None else TunnelStats(),
        )
        self.status_label.setText(f"● {line.text()}    {message}")

    # ---- 状态栏 ----

    def _update_status(self, state: TunnelState) -> None:
        service = self._service
        line = status_line(
            state,
            port=service.bound_port if service is not None else 0,
            peer=service.peer if service is not None else "",
            stats=service.stats() if service is not None else TunnelStats(),
        )
        self.status_label.setText(f"● {line.text()}")
        self.status_label.setStyleSheet(f"color: {line.color};")

    def _refresh_counters(self) -> None:
        if self._service is not None:
            self._update_status(self._service.state)

    # ---- 提示 ----

    def _warn(self, title: str, message: str) -> None:
        warn_nonmodal(self, title, message)

    # ---- 关闭 ----

    def shutdown(self) -> None:
        """窗口关闭时调用：停掉服务与定时器，不留孤儿线程。"""
        self._status_timer.stop()
        self.stop_service()
        self.log_view.flush()
