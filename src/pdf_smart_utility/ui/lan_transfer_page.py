"""Module 6 – Native In-App Wi-Fi / LAN File Transfer UI (ShareMe / Quick Transfer style).

100% inside the software — no web browser, no URL links, no internet:
- Automatic nearby PC discovery over local Wi-Fi / LAN
- Direct Send & Receive modes with drag-and-drop multi-file queue
- Instant Accept / Decline incoming transfer prompt + optional 6-digit PIN
- Real-time transfer speed (MB/s), progress bar, SHA-256 verification, and 1 GB per-file support
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.lan_transfer import (
    DEFAULT_LAN_PORT,
    MAX_LAN_TRANSFER_BYTES,
    DiscoveredDevice,
    LanDiscoveryService,
    LanTransferReceiver,
    TransferOffer,
    TransferResult,
    generate_pin,
    get_default_device_name,
    get_local_lan_ips,
)
from pdf_smart_utility.core.security import format_bytes
from pdf_smart_utility.core.workers import LanSendWorker


class _AnyFileDropBanner(QFrame):
    """Drag-and-drop area accepting any local files (up to 1 GB each) for Wi-Fi Send."""

    files_dropped = Signal(list)  # list[Path]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(64)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl = QLabel("<b>Drop files here to send</b>  or click <b>Add Files...</b> below (up to 1 GB per file)")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("color: #1E3A8A; font-size: 12.5px;")
        lay.addWidget(lbl)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths: list[Path] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                p = Path(local)
                if p.is_file():
                    paths.append(p)
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class LanTransferPage(QWidget):
    """Direct app-to-app Wi-Fi / LAN file transfer (ShareMe / Quick Transfer style)."""

    history_changed = Signal()
    _peers_updated_signal = Signal(list)
    _recv_event_signal = Signal(str)
    _recv_progress_signal = Signal(int, int, str)
    _recv_result_signal = Signal(object)
    _incoming_offer_signal = Signal(object, object, object)  # offer, threading.Event, dict

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()

        self._discovery: LanDiscoveryService | None = None
        self._receiver: LanTransferReceiver | None = None
        self._send_worker: LanSendWorker | None = None
        self._discovered_peers: list[DiscoveredDevice] = []
        self._send_queue: list[Path] = []
        self._received_items: list[TransferResult] = []
        self._pending_offer_events: list[threading.Event] = []

        self._peers_updated_signal.connect(self._on_peers_updated)
        self._recv_event_signal.connect(self._append_log)
        self._recv_progress_signal.connect(self._on_recv_progress)
        self._recv_result_signal.connect(self._on_recv_complete)
        self._incoming_offer_signal.connect(self._prompt_incoming_offer)

        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        if settings.default_output_dir and not self.recv_dir_edit.text().strip():
            self.recv_dir_edit.setText(settings.default_output_dir)

    def ensure_discovery_started(self) -> None:
        """Start local Wi-Fi UDP discovery when the user opens this page."""
        if self._discovery is not None:
            self._discovery.trigger_scan()
            return
        try:
            self._discovery = LanDiscoveryService(
                device_name=self.device_name_edit.text().strip() or get_default_device_name(),
                on_peers_changed=lambda peers: self._peers_updated_signal.emit(peers),
            )
            self._discovery.start()
            self._discovery.set_scanning(True)
        except OSError as exc:
            self.scan_status_lbl.setText(f"Auto-discovery unavailable ({exc}); use Direct IP below.")

    def shutdown_server(self) -> None:
        """Gracefully stop active transfers, receiver, and discovery service."""
        if self._send_worker and self._send_worker.isRunning():
            self._send_worker.cancel()
            self._send_worker.wait(1500)
        for ev in list(self._pending_offer_events):
            ev.set()
        self._pending_offer_events.clear()
        if self._receiver and self._receiver.is_running:
            self._receiver.stop()
        self._receiver = None
        if self._discovery is not None:
            self._discovery.stop()
            self._discovery = None

    def _default_receive_folder(self) -> str:
        if self.settings.default_output_dir:
            return self.settings.default_output_dir
        dl = Path.home() / "Downloads"
        return str(dl if dl.is_dir() else Path.home())

    # ---------- UI Construction ----------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)

        # Header
        title = QLabel("Wi-Fi File Transfer")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Direct in-app file transfer over local Wi-Fi / LAN (up to 1 GB per file) — "
            "no web browser or internet required. Works like ShareMe & Quick Transfer between PCs running this app."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        # This PC Identity Strip
        id_card = QFrame()
        id_card.setProperty("card", True)
        id_lay = QHBoxLayout(id_card)
        id_lay.setContentsMargins(14, 8, 14, 8)
        id_lay.setSpacing(12)

        id_lay.addWidget(QLabel("<b>This PC Name:</b>"))
        self.device_name_edit = QLineEdit(get_default_device_name())
        self.device_name_edit.setFixedWidth(210)
        self.device_name_edit.setPlaceholderText("Visible name on Wi-Fi")
        self.device_name_edit.textChanged.connect(self._on_device_name_changed)
        id_lay.addWidget(self.device_name_edit)

        ips = get_local_lan_ips()
        ip_text = ips[0] if ips else "127.0.0.1"
        self.local_ip_badge = QLabel(f"My Wi-Fi / LAN IP: <b>{ip_text}</b>")
        self.local_ip_badge.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.local_ip_badge.setStyleSheet(
            "color: #1E3A8A; background-color: #EFF6FF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 5px 10px; font-size: 12px;"
        )
        id_lay.addWidget(self.local_ip_badge)
        id_lay.addStretch()

        self.recv_indicator_badge = QLabel("Receive Mode: OFF")
        self.recv_indicator_badge.setStyleSheet(
            "color: #475569; background-color: #F1F5F9; border: 1px solid #CBD5E1; "
            "border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 600;"
        )
        id_lay.addWidget(self.recv_indicator_badge)
        root.addWidget(id_card)

        # Two main ShareMe-style tabs: Send & Receive
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_send_tab(), "  ↑   Send Files  ")
        self.tabs.addTab(self._build_receive_tab(), "  ↓   Receive Files  ")
        root.addWidget(self.tabs, 1)

    def _build_send_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # LEFT: Step 1 — Select Files
        left = QGroupBox("1. Select Files to Send (Max 1 GB Each)")
        l_lay = QVBoxLayout(left)
        l_lay.setSpacing(8)

        self.drop_banner = _AnyFileDropBanner()
        self.drop_banner.files_dropped.connect(self._add_send_paths)
        l_lay.addWidget(self.drop_banner)

        btn_bar = QHBoxLayout()
        add_btn = QPushButton("Add Files...")
        add_btn.setProperty("success", True)
        add_btn.clicked.connect(self._browse_send_files)
        rem_btn = QPushButton("Remove")
        rem_btn.clicked.connect(self._remove_selected_send_files)
        clr_btn = QPushButton("Clear All")
        clr_btn.clicked.connect(self._clear_send_queue)
        btn_bar.addWidget(add_btn)
        btn_bar.addWidget(rem_btn)
        btn_bar.addWidget(clr_btn)
        btn_bar.addStretch()
        l_lay.addLayout(btn_bar)

        self.send_table = QTableWidget(0, 2)
        self.send_table.setHorizontalHeaderLabels(["File Name", "Size"])
        self.send_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.send_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.send_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.send_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.send_table.verticalHeader().setVisible(False)
        l_lay.addWidget(self.send_table, 1)

        self.queue_summary_lbl = QLabel("0 files selected (0 B)")
        self.queue_summary_lbl.setStyleSheet("color: #475569; font-size: 12px; font-weight: 600;")
        l_lay.addWidget(self.queue_summary_lbl)

        # RIGHT: Step 2 — Choose Nearby PC (Radar + Direct IP fallback)
        right = QGroupBox("2. Choose Nearby PC on Same Wi-Fi / LAN")
        r_lay = QVBoxLayout(right)
        r_lay.setSpacing(8)

        scan_row = QHBoxLayout()
        self.scan_status_lbl = QLabel("● Scanning local Wi-Fi for nearby PCs with Receive ON...")
        self.scan_status_lbl.setStyleSheet("color: #2563EB; font-size: 12px; font-weight: 600;")
        self.rescan_btn = QPushButton("Rescan")
        self.rescan_btn.clicked.connect(self._trigger_rescan)
        scan_row.addWidget(self.scan_status_lbl, 1)
        scan_row.addWidget(self.rescan_btn)
        r_lay.addLayout(scan_row)

        self.nearby_list = QListWidget()
        self.nearby_list.setMinimumHeight(140)
        self.nearby_list.itemClicked.connect(self._on_nearby_device_clicked)
        self.nearby_list.itemDoubleClicked.connect(self._on_nearby_device_double_clicked)
        r_lay.addWidget(self.nearby_list, 1)

        # Direct IP fallback (still 100% native app-to-app TCP)
        direct_box = QGroupBox("Or Enter Receiver PC IP Directly (If Wi-Fi Blocks Discovery)")
        d_lay = QHBoxLayout(direct_box)
        d_lay.setSpacing(6)
        d_lay.addWidget(QLabel("IP:"))
        self.target_ip_edit = QLineEdit()
        self.target_ip_edit.setPlaceholderText("e.g. 192.168.50.45")
        d_lay.addWidget(self.target_ip_edit, 2)

        d_lay.addWidget(QLabel("Port:"))
        self.target_port_spin = QSpinBox()
        self.target_port_spin.setRange(1024, 65535)
        self.target_port_spin.setValue(DEFAULT_LAN_PORT)
        d_lay.addWidget(self.target_port_spin)

        d_lay.addWidget(QLabel("PIN:"))
        self.target_pin_edit = QLineEdit()
        self.target_pin_edit.setMaxLength(6)
        self.target_pin_edit.setPlaceholderText("If required")
        self.target_pin_edit.setFixedWidth(92)
        d_lay.addWidget(self.target_pin_edit)
        r_lay.addWidget(direct_box)

        action_row = QHBoxLayout()
        self.send_now_btn = QPushButton("↑  Send Files to Selected PC")
        self.send_now_btn.setProperty("primary", True)
        self.send_now_btn.setMinimumHeight(40)
        self.send_now_btn.clicked.connect(self._start_send)

        self.cancel_send_btn = QPushButton("Cancel")
        self.cancel_send_btn.setProperty("danger", True)
        self.cancel_send_btn.setMinimumHeight(40)
        self.cancel_send_btn.setEnabled(False)
        self.cancel_send_btn.clicked.connect(self._cancel_send)

        action_row.addWidget(self.send_now_btn, 3)
        action_row.addWidget(self.cancel_send_btn, 1)
        r_lay.addLayout(action_row)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        layout.addWidget(splitter, 1)

        # Bottom Live Progress Bar
        prog_card = QFrame()
        prog_card.setProperty("card", True)
        p_lay = QVBoxLayout(prog_card)
        p_lay.setContentsMargins(12, 8, 12, 8)
        p_lay.setSpacing(4)
        self.send_progress = QProgressBar()
        self.send_progress.setRange(0, 1000)
        self.send_progress.setValue(0)
        self.send_progress.setFormat("%p%")
        self.send_status_lbl = QLabel(
            "Select files on the left, turn ON 'Receive Files' on the other PC, then click the PC to send."
        )
        self.send_status_lbl.setWordWrap(True)
        self.send_status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        p_lay.addWidget(self.send_progress)
        p_lay.addWidget(self.send_status_lbl)
        layout.addWidget(prog_card)

        self._render_nearby_list()
        return page

    def _build_receive_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Top Receive Control Box
        ctrl_box = QGroupBox("Receive Files from Nearby PCs (ShareMe / Quick Transfer Mode)")
        c_lay = QVBoxLayout(ctrl_box)
        c_lay.setSpacing(8)

        btn_row = QHBoxLayout()
        self.start_recv_btn = QPushButton("↓  Start Receiving (Make PC Visible)")
        self.start_recv_btn.setProperty("success", True)
        self.start_recv_btn.setMinimumHeight(40)
        self.start_recv_btn.clicked.connect(self._start_receiving)

        self.stop_recv_btn = QPushButton("Stop Receiving")
        self.stop_recv_btn.setProperty("danger", True)
        self.stop_recv_btn.setMinimumHeight(40)
        self.stop_recv_btn.setEnabled(False)
        self.stop_recv_btn.clicked.connect(self._stop_receiving)

        btn_row.addWidget(self.start_recv_btn, 3)
        btn_row.addWidget(self.stop_recv_btn, 1)
        c_lay.addLayout(btn_row)

        self.recv_banner_lbl = QLabel(
            "Receive mode is <b>OFF</b>. Click <b>Start Receiving</b> to make this PC visible "
            "to nearby PCs running PDF Smart Utility on the same Wi-Fi / LAN."
        )
        self.recv_banner_lbl.setWordWrap(True)
        self.recv_banner_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.recv_banner_lbl.setStyleSheet(
            "color: #1E3A8A; background-color: #EFF6FF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 8px 10px; font-size: 12.5px;"
        )
        c_lay.addWidget(self.recv_banner_lbl)

        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Save Received Files To:"))
        self.recv_dir_edit = QLineEdit(self._default_receive_folder())
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_recv_dir)
        open_btn = QPushButton("Open Folder")
        open_btn.clicked.connect(self._open_recv_folder)
        folder_row.addWidget(self.recv_dir_edit, 1)
        folder_row.addWidget(browse_btn)
        folder_row.addWidget(open_btn)
        c_lay.addLayout(folder_row)

        opts_row = QHBoxLayout()
        self.ask_approval_chk = QCheckBox("Ask me to Accept / Decline incoming transfers")
        self.ask_approval_chk.setChecked(True)
        self.ask_approval_chk.toggled.connect(self._on_recv_options_changed)
        opts_row.addWidget(self.ask_approval_chk)

        opts_row.addSpacing(14)
        self.require_pin_chk = QCheckBox("Require 6-Digit PIN:")
        self.require_pin_chk.setChecked(False)
        self.require_pin_chk.toggled.connect(self._on_pin_toggle)
        opts_row.addWidget(self.require_pin_chk)

        self.pin_edit = QLineEdit(generate_pin())
        self.pin_edit.setMaxLength(6)
        self.pin_edit.setFixedWidth(86)
        self.pin_edit.setEnabled(False)
        self.new_pin_btn = QPushButton("New PIN")
        self.new_pin_btn.setEnabled(False)
        self.new_pin_btn.clicked.connect(self._regenerate_pin)
        opts_row.addWidget(self.pin_edit)
        opts_row.addWidget(self.new_pin_btn)

        opts_row.addSpacing(12)
        opts_row.addWidget(QLabel("Port:"))
        self.recv_port_spin = QSpinBox()
        self.recv_port_spin.setRange(1024, 65535)
        self.recv_port_spin.setValue(DEFAULT_LAN_PORT)
        opts_row.addWidget(self.recv_port_spin)
        opts_row.addStretch()
        c_lay.addLayout(opts_row)

        layout.addWidget(ctrl_box)

        # Incoming Transfer Progress
        recv_prog_card = QFrame()
        recv_prog_card.setProperty("card", True)
        rp_lay = QVBoxLayout(recv_prog_card)
        rp_lay.setContentsMargins(12, 8, 12, 8)
        rp_lay.setSpacing(4)
        self.recv_progress = QProgressBar()
        self.recv_progress.setRange(0, 1000)
        self.recv_progress.setValue(0)
        self.recv_progress.setFormat("%p%")
        self.recv_status_lbl = QLabel("Idle — waiting for incoming transfers.")
        self.recv_status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        rp_lay.addWidget(self.recv_progress)
        rp_lay.addWidget(self.recv_status_lbl)
        layout.addWidget(recv_prog_card)

        # Bottom Splitter: Received Files Table + Activity Log
        bottom_split = QSplitter(Qt.Orientation.Horizontal)

        recv_files_box = QGroupBox("Received Files (This Session)")
        rf_lay = QVBoxLayout(recv_files_box)
        self.received_table = QTableWidget(0, 3)
        self.received_table.setHorizontalHeaderLabels(["File Name", "Size", "From PC"])
        self.received_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.received_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.received_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.received_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.received_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.received_table.verticalHeader().setVisible(False)
        self.received_table.itemDoubleClicked.connect(lambda _it: self._open_recv_folder())
        rf_lay.addWidget(self.received_table, 1)

        log_box = QGroupBox("Live Transfer Activity Log")
        log_lay = QVBoxLayout(log_box)
        self.activity_log = QListWidget()
        log_lay.addWidget(self.activity_log, 1)

        bottom_split.addWidget(recv_files_box)
        bottom_split.addWidget(log_box)
        bottom_split.setStretchFactor(0, 3)
        bottom_split.setStretchFactor(1, 2)
        layout.addWidget(bottom_split, 1)

        return page

    # ---------- Shared Identity & Discovery Handlers ----------

    def _on_device_name_changed(self, text: str) -> None:
        cleaned = text.strip() or get_default_device_name()
        if self._discovery is not None:
            self._discovery.set_device_name(cleaned)
        if self._receiver is not None:
            self._receiver.set_device_name(cleaned)
            if self._receiver.is_running:
                self._update_recv_banner()

    def _trigger_rescan(self) -> None:
        self.ensure_discovery_started()
        if self._discovery is not None:
            self._discovery.trigger_scan()
        self.scan_status_lbl.setText("● Scanning local Wi-Fi for nearby PCs...")

    def _on_peers_updated(self, peers: list[DiscoveredDevice]) -> None:
        self._discovered_peers = list(peers)
        self._render_nearby_list()

    def _render_nearby_list(self) -> None:
        self.nearby_list.clear()
        if not self._discovered_peers:
            placeholder = QListWidgetItem(
                "No nearby PCs found yet.\n"
                "Open 'Wi-Fi File Transfer -> Receive Files' on the other PC and click 'Start Receiving'."
            )
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.nearby_list.addItem(placeholder)
            self.scan_status_lbl.setText("● Scanning local Wi-Fi for nearby PCs...")
            return

        self.scan_status_lbl.setText(
            f"● Found {len(self._discovered_peers)} nearby PC(s) on your Wi-Fi / LAN"
        )
        for dev in self._discovered_peers:
            badge = "PIN Required" if dev.require_pin else "Ready to Receive"
            label = f"🖥  {dev.device_name}   ({dev.ip}:{dev.port})   •   {badge}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, dev)
            self.nearby_list.addItem(item)

    def _on_nearby_device_clicked(self, item: QListWidgetItem) -> None:
        dev = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(dev, DiscoveredDevice):
            return
        self.target_ip_edit.setText(dev.ip)
        self.target_port_spin.setValue(dev.port)
        if dev.require_pin:
            self.target_pin_edit.setPlaceholderText("Enter 6-digit PIN")
        else:
            self.target_pin_edit.clear()
            self.target_pin_edit.setPlaceholderText("Not required")
        self.send_status_lbl.setText(
            f"Selected receiver: {dev.device_name} ({dev.ip}:{dev.port}). Click 'Send Files to Selected PC'."
        )

    def _on_nearby_device_double_clicked(self, item: QListWidgetItem) -> None:
        dev = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(dev, DiscoveredDevice):
            return
        self._on_nearby_device_clicked(item)
        if self._send_queue and self.send_now_btn.isEnabled():
            self._start_send()

    # ---------- Send Tab Actions ----------

    def _browse_send_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select File(s) to Send over Wi-Fi (Max 1 GB Each)", "", "All Files (*.*)"
        )
        if files:
            self._add_send_paths([Path(f) for f in files])

    def _add_send_paths(self, paths: list[Path]) -> None:
        errors: list[str] = []
        for p in paths:
            if not p.is_file():
                continue
            sz = p.stat().st_size
            if sz > MAX_LAN_TRANSFER_BYTES:
                errors.append(f"{p.name} ({format_bytes(sz)}) exceeds the 1 GB limit.")
                continue
            if p not in self._send_queue:
                self._send_queue.append(p)
        self._refresh_send_table()
        if errors:
            QMessageBox.warning(self, "File Size Limit", "\n".join(errors))

    def _remove_selected_send_files(self) -> None:
        rows = sorted({idx.row() for idx in self.send_table.selectedIndexes()}, reverse=True)
        for row in rows:
            if 0 <= row < len(self._send_queue):
                self._send_queue.pop(row)
        self._refresh_send_table()

    def _clear_send_queue(self) -> None:
        self._send_queue.clear()
        self._refresh_send_table()

    def _refresh_send_table(self) -> None:
        self.send_table.setRowCount(len(self._send_queue))
        total_bytes = 0
        for idx, p in enumerate(self._send_queue):
            sz = p.stat().st_size if p.is_file() else 0
            total_bytes += sz
            self.send_table.setItem(idx, 0, QTableWidgetItem(p.name))
            self.send_table.setItem(idx, 1, QTableWidgetItem(format_bytes(sz)))
        count = len(self._send_queue)
        noun = "file" if count == 1 else "files"
        self.queue_summary_lbl.setText(f"{count} {noun} selected ({format_bytes(total_bytes)} total)")

    def _selected_discovered_peer(self) -> DiscoveredDevice | None:
        item = self.nearby_list.currentItem()
        if item is not None:
            dev = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(dev, DiscoveredDevice):
                return dev
        return None

    def _start_send(self) -> None:
        if not self._send_queue:
            QMessageBox.information(self, "No Files Selected", "Please add at least one file to send.")
            return

        host = self.target_ip_edit.text().strip()
        port = self.target_port_spin.value()
        pin = self.target_pin_edit.text().strip()
        peer = self._selected_discovered_peer()

        if not host and peer is not None:
            host = peer.ip
            port = peer.port
            self.target_ip_edit.setText(host)
            self.target_port_spin.setValue(port)

        if not host:
            QMessageBox.warning(
                self,
                "Select a Receiver PC",
                "Click a nearby PC from the list (or enter the receiver PC's Wi-Fi IP address).",
            )
            return

        if peer is not None and peer.ip == host and peer.require_pin and not pin:
            entered, ok = QInputDialog.getText(
                self,
                "Pairing PIN Required",
                f"Enter the 6-digit PIN shown on {peer.device_name}:",
            )
            if not ok or not entered.strip():
                return
            pin = entered.strip()
            self.target_pin_edit.setText(pin)

        sender_name = self.device_name_edit.text().strip() or get_default_device_name()
        self._send_worker = LanSendWorker(
            host=host,
            port=port,
            file_paths=list(self._send_queue),
            sender_name=sender_name,
            pin=pin,
        )
        self.send_now_btn.setEnabled(False)
        self.cancel_send_btn.setEnabled(True)
        self.send_progress.setValue(0)
        self._send_worker.progress.connect(self._on_send_progress)
        self._send_worker.finished_results.connect(self._on_send_finished)
        self._send_worker.error_occurred.connect(self._on_send_error)
        self._send_worker.start()

    def _cancel_send(self) -> None:
        if self._send_worker and self._send_worker.isRunning():
            self._send_worker.cancel()
            self.send_status_lbl.setText("Cancelling transfer...")

    def _on_send_progress(self, cur: int, tot: int, msg: str) -> None:
        self.send_progress.setValue(cur)
        self.send_status_lbl.setText(msg)

    def _on_send_finished(self, results: list[TransferResult]) -> None:
        self.send_now_btn.setEnabled(True)
        self.cancel_send_btn.setEnabled(False)
        self.send_progress.setValue(1000)

        total_bytes = sum(r.size_bytes for r in results)
        total_time = sum(r.elapsed_seconds for r in results)
        speed_mb = (total_bytes / (1024 * 1024)) / max(0.05, total_time)
        peer_label = results[0].peer_name or results[0].peer_ip if results else "Peer"

        self.send_status_lbl.setText(
            f"Sent {len(results)} file(s) ({format_bytes(total_bytes)}) to {peer_label} "
            f"in {total_time:.1f}s ({speed_mb:.1f} MB/s) | SHA-256 verified."
        )

        for res in results:
            self.history.add_record(
                file_name=res.file_name,
                original_size_bytes=res.size_bytes,
                output_size_bytes=res.size_bytes,
                processing_type="LAN Send",
                status="Success",
                output_location=str(res.saved_path or ""),
                details=f"To {res.peer_name or res.peer_ip} ({res.peer_ip}) | SHA256: {res.sha256[:12]}...",
            )
        self.history_changed.emit()

        QMessageBox.information(
            self,
            "Transfer Complete",
            f"Successfully sent {len(results)} file(s) ({format_bytes(total_bytes)}) to {peer_label}.\n"
            f"Average speed: {speed_mb:.1f} MB/s • SHA-256 verified.",
        )

    def _on_send_error(self, message: str) -> None:
        self.send_now_btn.setEnabled(True)
        self.cancel_send_btn.setEnabled(False)
        self.send_status_lbl.setText(f"Transfer failed: {message}")
        QMessageBox.critical(self, "Transfer Error", message)

    # ---------- Receive Tab Actions ----------

    def _on_pin_toggle(self, checked: bool) -> None:
        self.pin_edit.setEnabled(checked)
        self.new_pin_btn.setEnabled(checked)
        if self._receiver and self._receiver.is_running:
            self._receiver.require_pin = checked
            if self._discovery is not None:
                self._discovery.set_announce(True, self._receiver.actual_port, checked)
            self._update_recv_banner()

    def _on_recv_options_changed(self) -> None:
        if self._receiver and self._receiver.is_running:
            self._receiver.require_approval = self.ask_approval_chk.isChecked()

    def _regenerate_pin(self) -> None:
        new_pin = generate_pin()
        self.pin_edit.setText(new_pin)
        if self._receiver and self._receiver.is_running:
            self._receiver.pin = new_pin
            self._update_recv_banner()
            self._append_log(f"Updated 6-digit PIN to {new_pin}.")

    def _browse_recv_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Folder for Received Files", self.recv_dir_edit.text().strip()
        )
        if folder:
            self.recv_dir_edit.setText(folder)
            if self._receiver:
                self._receiver.set_receive_dir(Path(folder))

    def _open_recv_folder(self) -> None:
        folder = Path(self.recv_dir_edit.text().strip() or self._default_receive_folder())
        folder.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            try:
                os.startfile(str(folder))  # type: ignore[attr-defined]
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _start_receiving(self) -> None:
        require_pin = self.require_pin_chk.isChecked()
        pin = self.pin_edit.text().strip()
        if require_pin and len(pin) < 4:
            QMessageBox.warning(self, "PIN Required", "Please enter a 4 to 6 digit PIN.")
            return

        recv_dir = Path(self.recv_dir_edit.text().strip() or self._default_receive_folder())
        device_name = self.device_name_edit.text().strip() or get_default_device_name()

        try:
            self._receiver = LanTransferReceiver(
                receive_dir=recv_dir,
                device_name=device_name,
                port=self.recv_port_spin.value(),
                require_pin=require_pin,
                pin=pin,
                require_approval=self.ask_approval_chk.isChecked(),
                on_event=lambda msg: self._recv_event_signal.emit(msg),
                on_incoming_offer=self._handle_incoming_offer_from_thread,
                on_progress=self._emit_recv_progress_scaled,
                on_transfer_complete=lambda res: self._recv_result_signal.emit(res),
            )
            actual_port = self._receiver.start()
            self.recv_port_spin.setValue(actual_port)
        except Exception as exc:
            QMessageBox.critical(
                self, "Receive Mode Error", f"Could not start local Wi-Fi receiver:\n{exc}"
            )
            return

        self.ensure_discovery_started()
        if self._discovery is not None:
            self._discovery.set_device_name(device_name)
            self._discovery.set_announce(True, actual_port, require_pin)

        self.start_recv_btn.setEnabled(False)
        self.stop_recv_btn.setEnabled(True)
        self.recv_port_spin.setEnabled(False)
        self.recv_indicator_badge.setText(f"● Receiving ({device_name})")
        self.recv_indicator_badge.setStyleSheet(
            "color: #15803D; background-color: #DCFCE7; border: 1px solid #86EFAC; "
            "border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 700;"
        )
        self._update_recv_banner()

    def _stop_receiving(self) -> None:
        if self._discovery is not None:
            self._discovery.set_announce(False)
        for ev in list(self._pending_offer_events):
            ev.set()
        self._pending_offer_events.clear()
        if self._receiver:
            self._receiver.stop()
            self._receiver = None

        self.start_recv_btn.setEnabled(True)
        self.stop_recv_btn.setEnabled(False)
        self.recv_port_spin.setEnabled(True)
        self.recv_indicator_badge.setText("Receive Mode: OFF")
        self.recv_indicator_badge.setStyleSheet(
            "color: #475569; background-color: #F1F5F9; border: 1px solid #CBD5E1; "
            "border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 600;"
        )
        self.recv_banner_lbl.setText(
            "Receive mode is <b>OFF</b>. Click <b>Start Receiving</b> to make this PC visible "
            "to nearby PCs running PDF Smart Utility."
        )
        self._append_log("Stopped receiving mode.")

    def _update_recv_banner(self) -> None:
        if not self._receiver or not self._receiver.is_running:
            return
        ips = get_local_lan_ips()
        primary_ip = ips[0] if ips else "127.0.0.1"
        pin_part = (
            f"  |  6-Digit PIN: <b>{self._receiver.pin}</b>"
            if self._receiver.require_pin
            else "  |  No PIN (Accept/Decline Prompt)"
        )
        self.recv_banner_lbl.setText(
            f"<b style='color:#15803D;'>● Visible on Local Wi-Fi / LAN as \"{self._receiver.device_name}\"</b><br>"
            f"Direct IP: <b>{primary_ip}</b>  |  Port: <b>{self._receiver.actual_port}</b>{pin_part}"
        )

    def _emit_recv_progress_scaled(self, cur: int, tot: int, msg: str) -> None:
        pct_milli = int((cur / max(1, tot)) * 1000)
        self._recv_progress_signal.emit(pct_milli, 1000, msg)

    def _on_recv_progress(self, cur: int, _tot: int, msg: str) -> None:
        self.recv_progress.setValue(cur)
        self.recv_status_lbl.setText(msg)

    def _handle_incoming_offer_from_thread(self, offer: TransferOffer) -> bool:
        """Called on the TCP receiver thread; blocks safely until GUI user clicks Accept or Decline."""
        ev = threading.Event()
        box: dict[str, bool] = {"accepted": False}
        self._pending_offer_events.append(ev)
        try:
            self._incoming_offer_signal.emit(offer, ev, box)
            ev.wait(timeout=60.0)
            return bool(box.get("accepted", False))
        finally:
            if ev in self._pending_offer_events:
                self._pending_offer_events.remove(ev)

    def _prompt_incoming_offer(
        self,
        offer: TransferOffer,
        decision_event: threading.Event,
        decision_box: dict,
    ) -> None:
        preview_lines = [
            f"• {f.name} ({format_bytes(f.size_bytes)})" for f in offer.files[:8]
        ]
        if len(offer.files) > 8:
            preview_lines.append(f"... and {len(offer.files) - 8} more file(s)")

        msg = QMessageBox(self)
        msg.setWindowTitle("Incoming Wi-Fi File Transfer")
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setText(
            f"<b>{offer.sender_name}</b> ({offer.sender_ip}) wants to send you "
            f"<b>{len(offer.files)} file(s)</b> ({format_bytes(offer.total_bytes)} total)."
        )
        msg.setInformativeText("\n".join(preview_lines))
        accept_btn = msg.addButton("Accept", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Decline", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(accept_btn)
        msg.exec()

        decision_box["accepted"] = msg.clickedButton() == accept_btn
        decision_event.set()

    def _on_recv_complete(self, res: TransferResult) -> None:
        self._received_items.append(res)
        row = self.received_table.rowCount()
        self.received_table.insertRow(row)
        self.received_table.setItem(row, 0, QTableWidgetItem(res.file_name))
        self.received_table.setItem(row, 1, QTableWidgetItem(format_bytes(res.size_bytes)))
        self.received_table.setItem(row, 2, QTableWidgetItem(res.peer_name or res.peer_ip))

        self.history.add_record(
            file_name=res.file_name,
            original_size_bytes=res.size_bytes,
            output_size_bytes=res.size_bytes,
            processing_type="LAN Receive",
            status="Success" if res.success else "Failed",
            output_location=str(res.saved_path or ""),
            details=f"From {res.peer_name or res.peer_ip} ({res.peer_ip}) | SHA256: {res.sha256[:12]}...",
        )
        self.history_changed.emit()

    def _append_log(self, message: str) -> None:
        self.activity_log.addItem(QListWidgetItem(message))
        self.activity_log.scrollToBottom()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.ensure_discovery_started()

    def closeEvent(self, event) -> None:
        self.shutdown_server()
        super().closeEvent(event)
