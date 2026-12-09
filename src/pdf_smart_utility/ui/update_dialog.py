"""Modal Update Dialog for downloading, SHA-256 verifying, and installing GitHub Releases."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.core.security import format_bytes
from pdf_smart_utility.core.updater import UpdateInfo, launch_installer
from pdf_smart_utility.core.workers import UpdateDownloadWorker


class UpdateDialog(QDialog):
    """Displays release details, downloads installer with progress, verifies SHA-256, and installs."""

    def __init__(self, info: UpdateInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self._worker: UpdateDownloadWorker | None = None
        self.setWindowTitle("Software Update Available")
        self.setMinimumWidth(480)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        title = QLabel(f"<b>New Version Available: v{self.info.latest_version}</b>")
        title.setStyleSheet("font-size: 16px; color: #0B1F4D;")
        layout.addWidget(title)

        size_str = format_bytes(self.info.size_bytes) if self.info.size_bytes > 0 else "Unknown size"
        sha_note = (
            f"SHA-256 Verified ({self.info.sha256[:12]}...)"
            if self.info.sha256
            else "GitHub Release Asset"
        )
        meta = QLabel(
            f"Installed: <b>v{self.info.current_version}</b>  →  "
            f"Latest: <b>v{self.info.latest_version}</b>  |  {size_str}  |  {sha_note}"
        )
        meta.setStyleSheet("color: #475569; font-size: 12px;")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        notes_lbl = QLabel("<b>What's New:</b>")
        layout.addWidget(notes_lbl)

        self.notes_box = QTextEdit()
        self.notes_box.setReadOnly(True)
        self.notes_box.setMaximumHeight(120)
        self.notes_box.setPlainText(
            self.info.release_notes or "Bug fixes, improvements, and updated features."
        )
        layout.addWidget(self.notes_box)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status_lbl = QLabel("Click 'Download & Install Now' to upgrade automatically.")
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.later_btn = QPushButton("Later")
        self.later_btn.clicked.connect(self._on_cancel_or_close)
        self.install_btn = QPushButton("Download && Install Now")
        self.install_btn.setProperty("primary", True)
        self.install_btn.setMinimumHeight(34)
        self.install_btn.clicked.connect(self._start_download)
        btn_row.addWidget(self.later_btn)
        btn_row.addWidget(self.install_btn)
        layout.addLayout(btn_row)

    def _start_download(self) -> None:
        self.install_btn.setEnabled(False)
        self.later_btn.setText("Cancel")
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.status_lbl.setText(f"Connecting to GitHub Releases for v{self.info.latest_version}...")

        self._worker = UpdateDownloadWorker(self.info)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_path.connect(self._on_downloaded)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, cur: int, _tot: int, msg: str) -> None:
        self.progress.setValue(cur)
        self.status_lbl.setText(msg)

    def _on_downloaded(self, installer_path: Path) -> None:
        self.progress.setValue(1000)
        self.status_lbl.setText("Verified! Launching installer to upgrade and restart...")
        try:
            launch_installer(installer_path)
        except Exception as exc:
            self._on_error(f"Downloaded update, but could not launch installer: {exc}")
            return
        self.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _on_error(self, message: str) -> None:
        self.install_btn.setEnabled(True)
        self.later_btn.setText("Close")
        self.status_lbl.setText(f"Update failed: {message}")
        QMessageBox.critical(self, "Update Error", message)

    def _on_cancel_or_close(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(1500)
        self.reject()

    def closeEvent(self, event) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(1500)
        super().closeEvent(event)
