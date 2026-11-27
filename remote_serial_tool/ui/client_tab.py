"""客户端 Tab（本地电脑）：管理虚拟串口对，随后连远程 TCP。

本票只做虚拟串口管理部分：选择驱动后端、创建/删除端口对、列出已有
端口对、在失败时原样展示驱动返回的报错。远程连接与注入面板随后续票实现。

驱动后端不可安全交付时（com0com）顶部显示警告横幅——它未签名，需要
系统处于 FLIGHTSIGNING 或每次开机按 F7。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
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
from remote_serial_tool.drivers.base import DriverError, VirtualPort, VirtualPortBackend
from remote_serial_tool.drivers.detect import (
    BACKEND_NAMES,
    describe_install_hint,
    find_driver_path,
    make_backend,
)

# 下拉框里显示的名字。顺序由 detect.BACKEND_NAMES 决定：HHD 是交付后端，
# com0com 只是开发期兜底，所以 HHD 在前。
BACKEND_LABELS = {"hhd": "HHD", "com0com": "com0com"}

# 每个后端的可执行文件不同名，输入框的标签跟着后端走。
PATH_LABELS = {"hhd": "rspcli.exe:", "com0com": "setupc.exe:"}

SECURE_BOOT_WARNING = (
    "⚠ 当前使用 {backend}，该驱动未签名，需要系统处于 FLIGHTSIGNING "
    "或每次开机按 F7。交付环境请改用 HHD。"
)


class ClientTab(QWidget):
    """客户端角色的界面容器：虚拟串口管理 + 远程连接参数。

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
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._backend = backend
        self._ports: list[VirtualPort] = []
        # 每个后端各自记住自己的路径，切走再切回来不会丢，也不会串台
        self._paths: dict[str, str] = {}

        layout = QVBoxLayout(self)
        layout.addWidget(self._build_driver_group())
        layout.addWidget(self._build_port_group(), 1)
        layout.addWidget(self._build_remote_group())
        layout.addStretch(0)

        self.refresh_ports()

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
        group = QFrame(self)
        group.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QHBoxLayout(group)

        layout.addWidget(QLabel("远程 IP:", group))
        self.host_edit = QLineEdit(self.config.remote_host, group)
        layout.addWidget(self.host_edit)

        layout.addWidget(QLabel("端口:", group))
        self.remote_port_edit = QLineEdit(str(self.config.remote_port), group)
        layout.addWidget(self.remote_port_edit)

        layout.addStretch(1)
        return group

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

    def _render_ports(self) -> None:
        self.port_list.clear()
        for port in self._ports:
            label = port.com_name or "(未命名)"
            if port.peer:
                label += f"  ↔  {port.peer}"
            item = QListWidgetItem(label, self.port_list)
            item.setData(Qt.ItemDataRole.UserRole, port)
        self.delete_button.setEnabled(bool(self._ports))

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

    # ---- 提示 ----

    def _show_info(self, title: str, text: str) -> None:
        self.status_label.setText(text)
        QMessageBox.information(self, title, text)

    def _show_error(self, title: str, text: str) -> None:
        self.status_label.setText(text)
        QMessageBox.critical(self, title, text)

    # ---- 配置 ----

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
