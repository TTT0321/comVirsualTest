"""客户端 Tab（本地电脑）：管理虚拟串口对，连接远程 TCP，旁观流量，注入命令。

票 4 建了虚拟串口管理（选择驱动后端、创建/删除虚拟串口对、原样展示
驱动报错），票 6 在它上面加了「远程连接」与「流量」，本票加「注入」：

- 端口下拉框只列已创建的虚拟串口对，并标出对端——用户要知道该把哪个
  COM 名交给第三方程序；
- 工具占用选中的那一端，把 TCP 与它双向中继；
- 状态行显示 空闲/连接中/运行中/重连中、远程地址与双向字节计数；
- 流量区复用 LogView，带时间戳与方向标记，支持 ASCII / HEX / HEX+ASCII
  三种显示模式、两个方向的独立开关，以及把日志保存到文件；
- 注入区可以往隧道（TCP 侧，第三方程序看不到）或虚拟串口（第三方程序
  会读到）写字节，支持 ASCII/HEX 与定时重复。

后端自动检测（spec 用户故事 8）：启动时按本机实际安装情况选默认后端，
下拉框里把没装的后端标出来，而不是假装两个都能用。

线程边界：worker 线程绝不碰 widget。ClientService 的回调可能来自连接线程
或隧道中继线程，因此一律先转成 Qt 信号（AutoConnection 跨线程时自动变
QueuedConnection），槽函数再动界面。注入的 RX 计数走的就是这条路。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from remote_serial_tool.admin import is_admin, relaunch_elevated
from remote_serial_tool.config import Config
from remote_serial_tool.core.client_service import ClientService
from remote_serial_tool.core.logfile import default_log_name, write_log
from remote_serial_tool.core.observer import Direction, DisplayMode
from remote_serial_tool.core.serial_ports import SerialPortError, SerialSettings
from remote_serial_tool.core.stats import TunnelStats
from remote_serial_tool.core.tunnel import TunnelState
from remote_serial_tool.drivers.base import DriverError, VirtualPort, VirtualPortBackend
from remote_serial_tool.drivers.detect import (
    BACKEND_NAMES,
    default_backend_name,
    describe_install_hint,
    find_backend_path,
    installed_backend_names,
    make_backend,
)
from remote_serial_tool.ui.client_status import (
    OccupyChoice,
    choose_occupancy,
    occupy_choices,
    port_label,
    status_line,
)
from remote_serial_tool.ui.dialogs import info_nonmodal, warn_nonmodal
from remote_serial_tool.ui.inject_panel import InjectPanel
from remote_serial_tool.ui.log_view import LogView

logger = logging.getLogger(__name__)

# 下拉框里显示的名字。顺序由 detect.BACKEND_NAMES 决定：HHD 是交付后端，
# com0com 只是开发期兜底，所以 HHD 在前。
BACKEND_LABELS = {"hhd": "HHD", "com0com": "com0com"}

# 交付后端。配置里的后端名不合法时退到它。
HHD_BACKEND_NAME = "hhd"

# 每个后端的可执行文件不同名，输入框的标签跟着后端走。
PATH_LABELS = {"hhd": "rspcli.exe:", "com0com": "setupc.exe:"}

# 没装的后端在下拉框里这样标出来，用户一眼看出「这个选不了」而不是
# 选了之后才发现点创建会失败。
UNAVAILABLE_SUFFIX = "（未安装）"

SECURE_BOOT_WARNING = (
    "⚠ 当前使用 {backend}，该驱动后端未签名，需要系统处于 FLIGHTSIGNING "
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
        # 上次列举失败的原因。空串表示列举成功——用来区分「没有端口对」
        # 与「读不到端口对」，这两者在界面上不能长得一样。
        self._list_error: str = ""
        # 每个后端各自记住自己的路径，切走再切回来不会丢，也不会串台
        self._paths: dict[str, str] = {}
        # 本机已安装的后端（spec 用户故事 8）。显式注入后端时不探测——
        # 测试与自检脚本用的是假后端，本机装没装与之无关。
        self._installed: set[str] = (
            set(BACKEND_NAMES) if backend is not None else installed_backend_names()
        )
        self._occupy_choices: list[OccupyChoice] = []
        self._service_factory = service_factory or self._default_service_factory
        self._service: ClientService | None = None
        # 注入面板的定时器接缝：测试可换成手动驱动的替身，避免真的等秒数
        self._inject_timer_factory = inject_timer_factory

        self._signals = _ClientSignals(self)
        self._signals.traffic.connect(self._on_traffic)
        self._signals.state.connect(self._on_state)

        layout = QVBoxLayout(self)
        # 顶部留够 QGroupBox 标题的高度（字体高 15px），否则第一个标题会被
        # 窗口边缘切掉一条
        layout.setContentsMargins(8, 18, 8, 8)
        layout.setSpacing(8)
        layout.addWidget(self._build_driver_group())
        layout.addWidget(self._build_port_group(), 2)
        layout.addWidget(self._build_remote_group())
        layout.addWidget(self._build_inject_group())
        layout.addWidget(self._build_traffic_group(), 3)

        self.refresh_ports()
        self._update_status(TunnelState.IDLE)
        self._set_inject_enabled(False)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_INTERVAL_MS)
        self._status_timer.timeout.connect(self._refresh_counters)
        self._status_timer.start()

    # ---- 构造 ----

    def _build_driver_group(self) -> QWidget:
        group = QGroupBox("驱动后端", self)
        layout = QVBoxLayout(group)

        self.warning_banner = QLabel("", group)
        self.warning_banner.setWordWrap(True)
        self.warning_banner.setStyleSheet(
            "QLabel { background: #4a3a00; color: #ffd866;"
            " border: 1px solid #8a6d00; border-radius: 4px; padding: 8px; }"
        )
        layout.addWidget(self.warning_banner)

        # 未提权时给一个自助出口。rspcli.exe 的 manifest 写死了
        # requireAdministrator，连 -list 都要管理员，所以没权限时整块
        # 虚拟串口功能都用不了——只警告不给办法等于让用户自己猜。
        self.relaunch_button = QPushButton("以管理员身份重启", group)
        self.relaunch_button.clicked.connect(self._on_relaunch_elevated)
        self.relaunch_button.setVisible(False)
        layout.addWidget(self.relaunch_button)

        row = QHBoxLayout()
        row.addWidget(QLabel("驱动后端:", group))

        self.backend_combo = QComboBox(group)
        for name in BACKEND_NAMES:
            self.backend_combo.addItem(self._backend_label(name), name)
        self._select_backend(self._initial_backend_name())
        self.backend_combo.currentIndexChanged.connect(self._on_backend_changed)
        row.addWidget(self.backend_combo)

        self.path_label = QLabel(PATH_LABELS["hhd"], group)
        row.addWidget(self.path_label)

        self._paths[self._current_backend_name()] = self.config.backend_path
        self.path_edit = QLineEdit(self.config.backend_path, group)
        self.path_edit.setPlaceholderText("留空则自动探测")
        self.path_edit.textEdited.connect(self._remember_path)
        row.addWidget(self.path_edit, 1)

        self.browse_button = QPushButton("浏览…", group)
        self.browse_button.clicked.connect(self._browse_for_backend)
        row.addWidget(self.browse_button)

        self.probe_button = QPushButton("检测", group)
        self.probe_button.clicked.connect(self._on_probe)
        row.addWidget(self.probe_button)

        self._update_path_label()
        layout.addLayout(row)
        return group

    def _build_port_group(self) -> QWidget:
        group = QGroupBox("虚拟串口对", self)
        layout = QVBoxLayout(group)

        self.port_list = QListWidget(group)
        self.port_list.currentRowChanged.connect(self._on_selection_changed)
        # 至少要能看见三四行，否则会被下面的流量区挤成一条缝
        self.port_list.setMinimumHeight(90)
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

        layout.addLayout(self._build_display_row(group))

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

        self.save_button = QPushButton("保存日志", group)
        self.save_button.clicked.connect(self.save_log)
        row.addWidget(self.save_button)
        row.addStretch(1)
        layout.addLayout(row)
        return group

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
        host: str,
        port: int,
        **callbacks,
    ) -> ClientService:
        return ClientService(settings, host, port, **callbacks)

    # ---- 后端 ----

    def _current_backend_name(self) -> str:
        return self.backend_combo.currentData() or self.config.backend

    def _backend_label(self, name: str) -> str:
        """下拉框里的一项。没装的后端标注出来（spec 用户故事 8）。

        只标注、不禁用：路径可以手填，用户也可能正准备装——禁用会让
        「先填路径再检测」这条路走不通。
        """
        label = BACKEND_LABELS.get(name, name)
        if name not in self._installed:
            label += UNAVAILABLE_SUFFIX
        return label

    def _initial_backend_name(self) -> str:
        """启动时选哪个后端。

        配置里存的后端优先（用户上次的选择），但它在配置里已不合法、或者
        本机确实一个后端都没装时，退到自动检测的结果。不因为「配置的那个
        没装」就换掉：路径可以手填，用户也可能正准备装。
        """
        configured = self.config.backend
        if configured in BACKEND_NAMES:
            return configured
        if self._installed:
            return default_backend_name()
        return HHD_BACKEND_NAME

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
        self.path_label.setText(PATH_LABELS.get(name, "驱动后端路径:"))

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
        # 没管理员权限时虚拟串口功能整块不可用（rspcli 的 manifest 写死了
        # requireAdministrator），这时才给「重启提权」这个出口
        self.relaunch_button.setVisible(not is_admin())

    def _on_relaunch_elevated(self) -> None:
        """以管理员身份重启自己，成功后关掉当前窗口。"""
        if not relaunch_elevated():
            self._show_error(
                "无法提权重启",
                "提权请求被拒绝或系统未允许。请关闭本窗口，右键程序选择"
                "「以管理员身份运行」。",
            )
            return
        window = self.window()
        window.close()

    # ---- 动作 ----

    def _browse_for_backend(self) -> None:
        name = self._current_backend_name()
        path, _ = QFileDialog.getOpenFileName(
            self, f"选择 {PATH_LABELS.get(name, '驱动后端')} 可执行文件",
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
            self._installed.add(self._current_backend_name())
            self._refresh_backend_labels()
            self._show_info("驱动后端可用", f"已找到 {self.backend.name}。")
            self.refresh_ports()
        else:
            self._show_error(
                "驱动后端不可用", describe_install_hint(self._current_backend_name())
            )

    def _refresh_backend_labels(self) -> None:
        """按最新探测结果重写下拉框文字，保持当前选择不变。"""
        current = self._current_backend_name()
        for index in range(self.backend_combo.count()):
            name = self.backend_combo.itemData(index)
            self.backend_combo.setItemText(index, self._backend_label(name))
        self._select_backend(current)

    def refresh_ports(self) -> None:
        """重新列举端口对。列举失败不弹窗——它每次构造都会跑一次。

        失败时列表里放一行说明而不是留空：空列表的意思是「本机确实没有
        端口对」，读取失败的意思是「我不知道有没有」。这两者长得一样的话，
        用户看到自己明明建过的端口对消失，只会以为工具坏了。

        刷新只读，运行中也能点。运行中把正在占用的那一端从下拉框里刷掉
        会让状态行显示不出来，所以这里把它补回候选。
        """
        self._update_warning_banner()
        self._list_error = ""
        try:
            self._ports = self.backend.list_ports()
        except (DriverError, ValueError) as exc:
            self._ports = []
            self._list_error = str(exc)
            self.status_label.setText(self._list_error)
        else:
            self.status_label.clear()
        self._render_ports()
        self._render_occupy_choices()

    def _render_ports(self) -> None:
        self.port_list.clear()
        for port in self._ports:
            item = QListWidgetItem(port_label(port), self.port_list)
            item.setData(Qt.ItemDataRole.UserRole, port)
        if not self._ports and self._list_error:
            # 读取失败：明确写「读不到」，不伪装成「没有端口」
            item = QListWidgetItem("⚠ 无法读取端口列表，原因见下方", self.port_list)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        # 删除会改系统状态，运行中一律灰掉；不看有没有端口
        self.delete_button.setEnabled(not self.is_running and bool(self._ports))

    def _render_occupy_choices(self) -> None:
        """把端口对展开成「可以占用的一端」，尽量保留当前选择。

        运行中把正在占用的那一端补回候选：刷新不该让用户看到自己正在用的
        端口从下拉框里消失。
        """
        previous = self.selected_occupy_port()
        self._occupy_choices = occupy_choices(self._ports)

        active = self._active_occupy_port()
        if active and not any(choice.port == active for choice in self._occupy_choices):
            # peer 留空，标签就只显示端口名本身，不拼出「（对端 使用中）」
            self._occupy_choices.insert(0, OccupyChoice(port=active, peer=""))

        self.occupy_combo.clear()
        for choice in self._occupy_choices:
            self.occupy_combo.addItem(choice.label, choice.port)

        wanted = choose_occupancy(self._occupy_choices, active or previous)
        index = self.occupy_combo.findData(wanted) if wanted else -1
        if index >= 0:
            self.occupy_combo.setCurrentIndex(index)
        # 没有虚拟串口对就没法占用——连接按钮必须灰掉，否则点了只会报错
        self.connect_button.setEnabled(bool(self._occupy_choices) and not self.is_running)

    def _active_occupy_port(self) -> str:
        """服务正在占用的那一端；没在运行时返回空串。"""
        service = self._service
        if service is None:
            return ""
        settings = getattr(service, "settings", None)
        return str(getattr(settings, "device", "") or "")

    def selected_occupy_port(self) -> str:
        data = self.occupy_combo.currentData()
        return str(data) if data else ""

    def _selected_port(self) -> VirtualPort | None:
        item = self.port_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _on_selection_changed(self, row: int) -> None:
        self.delete_button.setEnabled(row >= 0 and not self.is_running)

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

        self._show_info("已创建", f"虚拟串口对: {port_label(port)}")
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

        self._show_info("已删除", f"虚拟串口对: {port_label(port)}")
        self.refresh_ports()

    # ---- 连接 ----

    def connect_remote(self) -> bool:
        """连接服务端并占用选中的虚拟串口对。成功返回 True。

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
        )
        try:
            service.start()
        except SerialPortError as exc:
            self._set_status_message(str(exc))
            self._warn("虚拟串口无法打开", str(exc))
            return False
        except Exception as exc:  # 兜底：绝不让异常穿透到 Qt 事件循环
            logger.exception("连接服务端时出现未预期的错误")
            self._set_status_message(f"连接失败：{exc}")
            self._warn("无法连接", f"连接服务端失败：{exc}")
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
        # 刷新与「检测」始终可用：它们只读地探测驱动状态，运行中也可能想
        # 看看驱动有没有变化。真正会动系统的是创建/删除，那两个才该禁。
        for widget in (
            self.host_edit,
            self.remote_port_edit,
            self.occupy_combo,
            self.port_list,
            self.create_button,
            self.backend_combo,
            self.path_edit,
            self.browse_button,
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
        self.log_view.append_traffic(direction, timestamp, data)
        # 注入的 RX 计数来自同一条旁观流：回应是连续字节流，按方向归到
        # 对应目标的格子里（见 injection._target_for_direction）。
        self.inject_panel.record_traffic(direction, data)

    def _on_state(self, old: TunnelState, new: TunnelState) -> None:
        self._update_status(new)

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
        self.status_label.setText(f"已保存日志到 {written}")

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
        info_nonmodal(self, title, text)

    def _show_error(self, title: str, text: str) -> None:
        self.status_label.setText(text)
        warn_nonmodal(self, title, text)

    def _warn(self, title: str, message: str) -> None:
        warn_nonmodal(self, title, message)

    # ---- 配置 ----

    def _save_config(self, settings: SerialSettings, host: str, port: int) -> None:
        self.config.remote_host = host
        self.config.remote_port = port
        self.config.save()

    def sync_config(self) -> None:
        """把界面上的选择写回配置对象（由主窗口在关闭时保存）。"""
        self.config.backend = self._current_backend_name()
        self.config.backend_path = self.path_edit.text().strip()
        self.config.remote_host = self.host_edit.text().strip()
        try:
            self.config.remote_port = int(self.remote_port_edit.text().strip())
        except ValueError:
            pass

    def resolved_backend_path(self) -> str:
        """当前后端实际会用的可执行文件路径，供状态提示使用。"""
        return find_backend_path(
            self._current_backend_name(), self.path_edit.text().strip()
        )

    # ---- 关闭 ----

    def shutdown(self) -> None:
        """窗口关闭时调用：断开连接、停掉定时器与日志刷新，不留孤儿线程。"""
        self._status_timer.stop()
        self.inject_panel.shutdown()
        self.disconnect_remote()
        self.log_view.flush()
