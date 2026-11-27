"""客户端 Tab（本地电脑）：管理虚拟串口对，连接远程 TCP，旁观流量，注入命令。

票 4 建了虚拟串口管理（选择驱动后端、创建/删除端口对、原样展示驱动报错），
票 6 在它上面加了「远程连接」与「流量」，本票加「注入」：

- 端口下拉框只列已创建的虚拟端口，并标出对端——用户要知道该把哪个 COM 名
  交给第三方程序；
- 工具占用选中的那一端，把 TCP 与它双向中继；
- 状态行显示 空闲/连接中/运行中/重连中、远程地址与双向字节计数；
- 流量区复用 LogView，带时间戳与方向标记；
- 注入区可以往隧道（TCP 侧，第三方程序看不到）或虚拟串口（第三方程序
  会读到）写字节，支持 ASCII/HEX 与定时重复。

线程边界：worker 线程绝不碰 widget。ClientService 的回调可能来自连接线程
或隧道中继线程，因此一律先转成 Qt 信号（AutoConnection 跨线程时自动变
QueuedConnection），槽函数再动界面。注入的 RX 计数走的就是这条路。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from remote_serial_tool.config import Config
from remote_serial_tool.core.client_service import ClientService
from remote_serial_tool.core.observer import Direction, format_traffic_line
from remote_serial_tool.core.serial_ports import SerialPortError, SerialSettings
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import DriverError, VirtualPort, VirtualPortBackend
from remote_serial_tool.drivers.detect import (
    BACKEND_NAMES,
    describe_install_hint,
    find_driver_path,
    make_backend,
)
from remote_serial_tool.ui.client_status import (
    OccupyChoice,
    choose_occupancy,
    occupy_choices,
    status_line,
)
from remote_serial_tool.ui.inject_panel import InjectPanel
from remote_serial_tool.ui.log_view import LogView

logger = logging.getLogger(__name__)

# 下拉框里显示的名字。顺序由 detect.BACKEND_NAMES 决定：HHD 是交付后端，
# com0com 只是开发期兜底，所以 HHD 在前。
BACKEND_LABELS = {"hhd": "HHD", "com0com": "com0com"}

# 每个后端的可执行文件不同名，输入框的标签跟着后端走。
PATH_LABELS = {"hhd": "rspcli.exe:", "com0com": "setupc.exe:"}

SECURE_BOOT_WARNING = (
    "⚠ 当前使用 {backend}，该驱动未签名，需要系统处于 FLIGHTSIGNING "
    "或每次开机按 F7。交付环境请改用 HHD。"
)

# 状态栏刷新间隔。计数器不必每帧更新。
STATUS_INTERVAL_MS = 200

# 工具占用虚拟串口时的串口参数。第三方程序通常用 115200 8N1 打开对端；
# 虚拟串口对不真的按波特率传数据，但参数不一致会让某些程序读不到数据。
OCCUPY_BAUDRATE = 115200


class _ClientSignals(QObject):
    """把 worker 线程的回调搬到 GUI 线程的信号载体。"""

    traffic = Signal(object, float, bytes)  # (Direction, timestamp, data)
    state = Signal(object, object)  # (旧 TunnelState, 新 TunnelState)
    failure = Signal(str)


class ClientTab(QWidget):
    """客户端角色的界面容器：虚拟串口管理 + 远程连接 + 流量。

    后端对象按需构造，配置一变就重建——这样路径改错时错误立刻出现，
    而不是等到点创建才炸。切换后端也会重建并重新列举端口，因为两个
    后端的端口集合本来就不一样。
    """

    def __init__(
        self,
        config: Config,
        parent=None,
        *,
        backend: VirtualPortBackend | None = None,
        service_factory=None,
        inject_timer_factory=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._backend = backend
        self._ports: list[VirtualPort] = []
        # 每个后端各自记住自己的路径，切走再切回来不会丢，也不会串台
        self._paths: dict[str, str] = {}
        self._occupy_choices: list[OccupyChoice] = []
        self._service_factory = service_factory or self._default_service_factory
        self._service: ClientService | None = None
        # 注入面板的定时器接缝：测试可换成手动驱动的替身，避免真的等秒数
        self._inject_timer_factory = inject_timer_factory

        self._signals = _ClientSignals(self)
        self._signals.traffic.connect(self._on_traffic)
        self._signals.state.connect(self._on_state)
        self._signals.failure.connect(self._on_failure)

        layout = QVBoxLayout(self)
        layout.addWidget(self._build_driver_group())
        layout.addWidget(self._build_port_group(), 1)
        layout.addWidget(self._build_remote_group())
        layout.addWidget(self._build_inject_group())
        layout.addWidget(self._build_traffic_group(), 2)

        self.refresh_ports()
        self._update_status(TunnelState.IDLE)
        self._set_inject_enabled(False)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_INTERVAL_MS)
        self._status_timer.timeout.connect(self._refresh_counters)
        self._status_timer.start()

    # ---- 构造 ----

    def _build_driver_group(self) -> QWidget:
        group = QFrame(self)
        group.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(group)

        self.warning_banner = QLabel("", group)
        self.warning_banner.setWordWrap(True)
        self.warning_banner.setStyleSheet(
            "QLabel { background: #4a3a00; color: #ffd866;"
            " border: 1px solid #8a6d00; border-radius: 4px; padding: 8px; }"
        )
        layout.addWidget(self.warning_banner)

        row = QHBoxLayout()
        row.addWidget(QLabel("驱动后端:", group))

        self.backend_combo = QComboBox(group)
        for name in BACKEND_NAMES:
            self.backend_combo.addItem(BACKEND_LABELS.get(name, name), name)
        self._select_backend(self.config.backend)
        self.backend_combo.currentIndexChanged.connect(self._on_backend_changed)
        row.addWidget(self.backend_combo)

        self.path_label = QLabel(PATH_LABELS["hhd"], group)
        row.addWidget(self.path_label)

        self._paths[self._current_backend_name()] = self.config.driver_path
        self.path_edit = QLineEdit(self.config.driver_path, group)
        self.path_edit.setPlaceholderText("留空则自动探测")
        self.path_edit.textEdited.connect(self._remember_path)
        row.addWidget(self.path_edit, 1)

        self.browse_button = QPushButton("浏览…", group)
        self.browse_button.clicked.connect(self._browse_for_driver)
        row.addWidget(self.browse_button)

        self.probe_button = QPushButton("检测", group)
        self.probe_button.clicked.connect(self._on_probe)
        row.addWidget(self.probe_button)

        self._update_path_label()
        layout.addLayout(row)
        return group

    def _build_port_group(self) -> QWidget:
        group = QFrame(self)
        group.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(group)

        row = QHBoxLayout()
        row.addWidget(QLabel("虚拟串口对:", group))

        self.port_list = QListWidget(group)
        self.port_list.currentRowChanged.connect(self._on_selection_changed)
        layout.addWidget(self.port_list, 1)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("起始编号:", group))
        self.com_number_spin = QSpinBox(group)
        self.com_number_spin.setRange(0, 255)
        self.com_number_spin.setSpecialValueText("自动")
        self.com_number_spin.setValue(0)
        controls.addWidget(self.com_number_spin)

        self.create_button = QPushButton("创建虚拟串口对", group)
        self.create_button.clicked.connect(self._on_create)
        controls.addWidget(self.create_button)

        self.delete_button = QPushButton("删除", group)
        self.delete_button.clicked.connect(self._on_delete)
        self.delete_button.setEnabled(False)
        controls.addWidget(self.delete_button)

        self.refresh_button = QPushButton("刷新", group)
        self.refresh_button.clicked.connect(self.refresh_ports)
        controls.addWidget(self.refresh_button)

        controls.addStretch(1)
        layout.addLayout(controls)

        self.status_label = QLabel("", group)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status_label)
        return group

    def _build_remote_group(self) -> QWidget:
        group = QGroupBox("远程连接", self)
        outer = QVBoxLayout(group)

        row = QHBoxLayout()
        row.addWidget(QLabel("远程 IP:", group))
        self.host_edit = QLineEdit(self.config.remote_host, group)
        self.host_edit.setMinimumWidth(140)
        row.addWidget(self.host_edit)

        row.addWidget(QLabel("端口:", group))
        self.remote_port_edit = QLineEdit(str(self.config.remote_port), group)
        self.remote_port_edit.setMaximumWidth(80)
        row.addWidget(self.remote_port_edit)

        row.addWidget(QLabel("工具占用:", group))
        self.occupy_combo = QComboBox(group)
        self.occupy_combo.setMinimumContentsLength(18)
        row.addWidget(self.occupy_combo, 1)

        self.connect_button = QPushButton("连接", group)
        self.connect_button.clicked.connect(self.connect_remote)
        row.addWidget(self.connect_button)

        self.disconnect_button = QPushButton("断开", group)
        self.disconnect_button.clicked.connect(self.disconnect_remote)
        self.disconnect_button.setEnabled(False)
        row.addWidget(self.disconnect_button)
        outer.addLayout(row)

        self.tunnel_status_label = QLabel("", group)
        self.tunnel_status_label.setWordWrap(True)
        self.tunnel_status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        outer.addWidget(self.tunnel_status_label)
        return group

    def _build_inject_group(self) -> QWidget:
        """注入面板。服务提供者是个 lambda：连接与断开由本类管，
        面板在真正发送时才去取当前服务，不会持有一个过期的引用。"""
        self.inject_panel = InjectPanel(
            self,
            service_provider=lambda: self._service,
            timer_factory=self._inject_timer_factory,
        )
        return self.inject_panel

    def _build_traffic_group(self) -> QWidget:
        group = QGroupBox("流量", self)
        layout = QVBoxLayout(group)

        self.log_view = LogView(self.config.max_log_lines, group)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono)
        layout.addWidget(self.log_view, 1)

        row = QHBoxLayout()
        row.addWidget(QLabel("行数上限:", group))
        self.max_lines_spin = QSpinBox(group)
        self.max_lines_spin.setRange(100, 1_000_000)
        self.max_lines_spin.setSingleStep(1000)
        self.max_lines_spin.setValue(self.config.max_log_lines)
        self.max_lines_spin.valueChanged.connect(self._on_max_lines_changed)
        row.addWidget(self.max_lines_spin)

        self.clear_button = QPushButton("清空", group)
        self.clear_button.clicked.connect(self.log_view.clear_log)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        layout.addLayout(row)
        return group

    def _default_service_factory(
        self,
        settings: SerialSettings,
        host: str,
        port: int,
        **callbacks,
    ) -> ClientService:
        return ClientService(settings, host, port, **callbacks)

    # ---- 后端 ----

    def _current_backend_name(self) -> str:
        return self.backend_combo.currentData() or self.config.backend

    @property
    def backend(self) -> VirtualPortBackend:
        """当前后端。显式注入优先（测试用），否则按配置构造。"""
        if self._backend is None:
            self._backend = make_backend(
                self._current_backend_name(),
                self.path_edit.text().strip(),
            )
        return self._backend

    def _select_backend(self, name: str) -> None:
        index = self.backend_combo.findData(name)
        self.backend_combo.setCurrentIndex(index if index >= 0 else 0)

    def _on_backend_changed(self, _index: int) -> None:
        """切换后端：重建后端对象并重新列举端口。

        端口列表必须刷新——两个后端的端口集合完全独立，留着上一个后端
        的列表会让用户对着不存在的端口点删除。
        """
        self.path_edit.setText(self._paths.get(self._current_backend_name(), ""))
        self._update_path_label()
        self._invalidate_backend()
        self.refresh_ports()

    def _remember_path(self, text: str) -> None:
        """按后端记住手填的路径，切换来回时各自恢复。"""
        self._paths[self._current_backend_name()] = text
        self._invalidate_backend()

    def _update_path_label(self) -> None:
        name = self._current_backend_name()
        self.path_label.setText(PATH_LABELS.get(name, "驱动路径:"))

    def _invalidate_backend(self) -> None:
        self._backend = None
        self._update_warning_banner()

    def _update_warning_banner(self) -> None:
        """后端不安全时显示横幅。构造后端失败也当作不安全，别静默放行。"""
        name = self._current_backend_name()
        try:
            backend = self.backend
            safe = backend.is_secure_boot_safe()
            # 横幅点名的是实际在用的后端，不是下拉框里的选择
            name = backend.name or name
        except ValueError:
            safe = False
        self.warning_banner.setText(SECURE_BOOT_WARNING.format(backend=name))
        self.warning_banner.setVisible(not safe)

    # ---- 动作 ----

    def _browse_for_driver(self) -> None:
        name = self._current_backend_name()
        path, _ = QFileDialog.getOpenFileName(
            self, f"选择 {PATH_LABELS.get(name, '驱动')} 可执行文件",
            self.path_edit.text(), "可执行文件 (*.exe)"
        )
        if path:
            self.path_edit.setText(path)
            self._remember_path(path)

    def _on_probe(self) -> None:
        self._invalidate_backend()
        try:
            installed = self.backend.probe()
        except ValueError as exc:
            self._show_error("无法构造驱动后端", str(exc))
            return
        if installed:
            self._show_info("驱动可用", f"已找到 {self.backend.name}。")
            self.refresh_ports()
        else:
            self._show_error(
                "驱动不可用", describe_install_hint(self._current_backend_name())
            )

    def refresh_ports(self) -> None:
        """重新列举端口对。列举失败不弹窗——它每次构造都会跑一次。

        但失败要写进状态栏：HHD 未提权时列举必然失败，静默显示空列表
        会被读成「本机没有端口对」，用户就会去点创建，然后拿到一个
        更难懂的错。
        """
        self._update_warning_banner()
        try:
            self._ports = self.backend.list_ports()
        except (DriverError, ValueError) as exc:
            self._ports = []
            self.status_label.setText(str(exc))
        else:
            self.status_label.clear()
        self._render_ports()
        self._render_occupy_choices()

    def _render_ports(self) -> None:
        self.port_list.clear()
        for port in self._ports:
            label = port.com_name or "(未命名)"
            if port.peer:
                label += f"  ↔  {port.peer}"
            item = QListWidgetItem(label, self.port_list)
            item.setData(Qt.ItemDataRole.UserRole, port)
        self.delete_button.setEnabled(bool(self._ports))

    def _render_occupy_choices(self) -> None:
        """把端口对展开成「可以占用的一端」，尽量保留当前选择。"""
        previous = self.selected_occupy_port()
        self._occupy_choices = occupy_choices(self._ports)
        self.occupy_combo.clear()
        for choice in self._occupy_choices:
            self.occupy_combo.addItem(choice.label, choice.port)

        wanted = choose_occupancy(self._occupy_choices, previous)
        index = self.occupy_combo.findData(wanted) if wanted else -1
        if index >= 0:
            self.occupy_combo.setCurrentIndex(index)
        # 没有虚拟端口就没法占用——连接按钮必须灰掉，否则点了只会报错
        self.connect_button.setEnabled(bool(self._occupy_choices) and not self.is_running)

    def selected_occupy_port(self) -> str:
        data = self.occupy_combo.currentData()
        return str(data) if data else ""

    def _selected_port(self) -> VirtualPort | None:
        item = self.port_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _on_selection_changed(self, row: int) -> None:
        self.delete_button.setEnabled(row >= 0)

    def _on_create(self) -> None:
        number = self.com_number_spin.value() or None
        try:
            port = self.backend.create(number)
        except DriverError as exc:
            # 驱动原样输出，不替换成通用错误
            self._show_error("创建虚拟串口对失败", str(exc))
            return
        except ValueError as exc:
            self._show_error("无法构造驱动后端", str(exc))
            return

        self._show_info("已创建", f"虚拟串口对: {port.com_name} ↔ {port.peer or '?'}")
        self.refresh_ports()

    def _on_delete(self) -> None:
        port = self._selected_port()
        if port is None:
            return
        try:
            self.backend.delete(port)
        except DriverError as exc:
            self._show_error("删除虚拟串口对失败", str(exc))
            return

        self._show_info("已删除", f"虚拟串口对: {port.com_name}")
        self.refresh_ports()

    # ---- 连接 ----

    def connect_remote(self) -> bool:
        """连接远程端并占用选中的虚拟端口。成功返回 True。

        失败一律以状态行说明，不抛给 Qt 事件循环。
        """
        if self._service is not None:
            return True

        device = self.selected_occupy_port()
        if not device:
            self._set_status_message("请先创建并选择一个虚拟串口对。")
            return False

        host = self.host_edit.text().strip()
        if not host:
            self._set_status_message("请填写远程 IP。")
            return False

        try:
            port = int(self.remote_port_edit.text().strip())
        except ValueError:
            self._set_status_message("远程端口必须是数字。")
            return False
        if not 1 <= port <= 65535:
            self._set_status_message("远程端口必须在 1–65535 之间。")
            return False

        settings = SerialSettings(
            device=device,
            baudrate=OCCUPY_BAUDRATE,
            bytesize=8,
            parity="None",
            stopbits="1",
        )
        service = self._service_factory(
            settings,
            host,
            port,
            on_state=self._signals.state.emit,
            on_traffic=self._signals.traffic.emit,
            on_error=self._signals.failure.emit,
        )
        try:
            service.start()
        except SerialPortError as exc:
            self._set_status_message(str(exc))
            self._warn("虚拟串口无法打开", str(exc))
            return False
        except Exception as exc:  # 兜底：绝不让异常穿透到 Qt 事件循环
            logger.exception("连接远程端时出现未预期的错误")
            self._set_status_message(f"连接失败：{exc}")
            self._warn("无法连接", f"连接远程端失败：{exc}")
            return False

        self._service = service
        self._save_config(settings, host, port)
        self._set_running_ui(True)
        self._update_status(service.state)
        return True

    def disconnect_remote(self) -> None:
        """断开并释放隧道、虚拟串口、socket 与重连定时器。"""
        service = self._service
        self._service = None
        if service is not None:
            try:
                service.stop()
            except Exception:
                logger.exception("断开时出错")
        self._set_running_ui(False)
        self._update_status(TunnelState.IDLE)

    @property
    def service(self) -> ClientService | None:
        return self._service

    @property
    def is_running(self) -> bool:
        return self._service is not None

    def _set_running_ui(self, running: bool) -> None:
        self.connect_button.setEnabled(not running and bool(self._occupy_choices))
        self.disconnect_button.setEnabled(running)
        for widget in (
            self.host_edit,
            self.remote_port_edit,
            self.occupy_combo,
            self.port_list,
            self.create_button,
            self.refresh_button,
            self.backend_combo,
            self.path_edit,
            self.browse_button,
            self.probe_button,
        ):
            widget.setEnabled(not running)
        # 端口列表的删除按钮跟着选择走，运行时一律灰掉
        self.delete_button.setEnabled(not running and bool(self._ports))
        # 注入必须先连着才发得出去；断开时把定时任务也停掉
        self._set_inject_enabled(running)

    def _set_inject_enabled(self, connected: bool) -> None:
        self.inject_panel.set_enabled_for_connection(connected)

    # ---- 来自 worker 线程的信号槽 ----

    def _on_traffic(self, direction: Direction, timestamp: float, data: bytes) -> None:
        self.log_view.append_line(direction, format_traffic_line(direction, timestamp, data))
        # 注入的 RX 计数来自同一条旁观流：回应是连续字节流，按方向归到
        # 对应目标的格子里（见 injection.reply_direction）。
        self.inject_panel.record_traffic(direction, data)

    def _on_state(self, old: TunnelState, new: TunnelState) -> None:
        self._update_status(new)

    def _on_failure(self, message: str) -> None:
        self._set_status_message(message)

    def _on_max_lines_changed(self, value: int) -> None:
        self.config.max_log_lines = int(value)
        self.log_view.set_max_lines(int(value))

    # ---- 状态栏 ----

    def _update_status(self, state: TunnelState) -> None:
        service = self._service
        line = status_line(
            state,
            remote=service.remote_label if service is not None else "",
            port=self.selected_occupy_port() if service is not None else "",
            stats=service.stats() if service is not None else TunnelStats(),
        )
        self.tunnel_status_label.setText(f"● {line.text()}")
        self.tunnel_status_label.setStyleSheet(f"color: {line.color};")

    def _set_status_message(self, message: str) -> None:
        """状态行临时改成一句提示。下一次状态刷新会覆盖它。"""
        self.tunnel_status_label.setText(message)
        self.tunnel_status_label.setStyleSheet("color: #d29922;")

    def _refresh_counters(self) -> None:
        if self._service is not None:
            self._update_status(self._service.state)

    # ---- 提示 ----

    def _show_info(self, title: str, text: str) -> None:
        self.status_label.setText(text)
        QMessageBox.information(self, title, text)

    def _show_error(self, title: str, text: str) -> None:
        self.status_label.setText(text)
        QMessageBox.critical(self, title, text)

    def _warn(self, title: str, message: str) -> None:
        """错误提示。非模态弹窗，避免挡住用户继续操作。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()

    # ---- 配置 ----

    def _save_config(self, settings: SerialSettings, host: str, port: int) -> None:
        self.config.remote_host = host
        self.config.remote_port = port
        self.config.save()

    def sync_config(self) -> None:
        """把界面上的选择写回配置对象（由主窗口在关闭时保存）。"""
        self.config.backend = self._current_backend_name()
        self.config.driver_path = self.path_edit.text().strip()
        self.config.remote_host = self.host_edit.text().strip()
        try:
            self.config.remote_port = int(self.remote_port_edit.text().strip())
        except ValueError:
            pass

    def resolved_driver_path(self) -> str:
        """当前后端实际会用的可执行文件路径，供状态提示使用。"""
        return find_driver_path(
            self._current_backend_name(), self.path_edit.text().strip()
        )

    # ---- 关闭 ----

    def shutdown(self) -> None:
        """窗口关闭时调用：断开连接、停掉定时器与日志刷新，不留孤儿线程。"""
        self._status_timer.stop()
        self.inject_panel.shutdown()
        self.disconnect_remote()
        self.log_view.flush()
