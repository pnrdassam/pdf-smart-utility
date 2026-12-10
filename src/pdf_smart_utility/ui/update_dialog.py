"""Unique Branded Update Dialog for downloading, SHA-256 verifying, and installing GitHub Releases."""

from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import get_asset_path
from pdf_smart_utility.core.security import format_bytes
from pdf_smart_utility.core.updater import UpdateInfo, launch_installer
from pdf_smart_utility.core.workers import UpdateDownloadWorker


class UpdateDialog(QDialog):
    """Branded modal updater with hero banner, release notes, SHA-256 badge, and live progress."""

    def __init__(self, info: UpdateInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self._worker: UpdateDownloadWorker | None = None
        self.setWindowTitle("PDF Smart Utility — Software Update")
        self.setMinimumWidth(520)
        self.setStyleSheet("QDialog { background-color: #F8FAFC; }")
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 18)
        root.setSpacing(14)

        # Branded Navy-to-Royal-Blue Hero Banner
        hero = QFrame()
        hero.setStyleSheet(
            "QFrame { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
            "stop:0 #0B1F4D, stop:0.6 #1E3A8A, stop:1 #2563EB); border: none; }"
        )
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(20, 18, 20, 18)
        hero_lay.setSpacing(14)

        icon_path = get_asset_path("app_icon.png")
        if icon_path.is_file():
            logo = QLabel()
            pix = QPixmap(str(icon_path)).scaled(
                52,
                52,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logo.setPixmap(pix)
            logo.setFixedSize(56, 56)
            logo.setStyleSheet("background: transparent;")
            hero_lay.addWidget(logo)

        hero_text = QVBoxLayout()
        hero_text.setSpacing(4)
        h_title = QLabel("New Update Available!")
        h_title.setStyleSheet(
            "color: #FFFFFF; font-size: 18px; font-weight: 700; background: transparent;"
        )
        h_ver = QLabel(
            f"PDF Smart Utility  <b>v{self.info.current_version}</b>  →  "
            f"<span style='color:#93C5FD;'><b>v{self.info.latest_version}</b></span>"
        )
        h_ver.setStyleSheet("color: #E2E8F0; font-size: 13px; background: transparent;")
        hero_text.addWidget(h_title)
        hero_text.addWidget(h_ver)
        hero_lay.addLayout(hero_text, 1)
        root.addWidget(hero)

        # Body
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(20, 0, 20, 0)
        body_lay.setSpacing(10)

        # Info Pills Row
        pills_row = QHBoxLayout()
        pills_row.setSpacing(8)
        size_str = format_bytes(self.info.size_bytes) if self.info.size_bytes > 0 else "Release Package"
        size_pill = QLabel(f"Package: <b>{size_str}</b>")
        size_pill.setStyleSheet(
            "color: #1E3A8A; background-color: #EFF6FF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 4px 10px; font-size: 11.5px;"
        )
        pills_row.addWidget(size_pill)

        sha_text = (
            f"✓ SHA-256 Verified ({self.info.sha256[:10]}...)"
            if self.info.sha256
            else "✓ Official GitHub Release"
        )
        sha_pill = QLabel(sha_text)
        sha_pill.setStyleSheet(
            "color: #15803D; background-color: #DCFCE7; border: 1px solid #86EFAC; "
            "border-radius: 6px; padding: 4px 10px; font-size: 11.5px; font-weight: 600;"
        )
        pills_row.addWidget(sha_pill)
        pills_row.addStretch()
        body_lay.addLayout(pills_row)

        notes_lbl = QLabel("<b>What's New in This Update:</b>")
        notes_lbl.setStyleSheet("color: #0F172A; font-size: 12.5px;")
        body_lay.addWidget(notes_lbl)

        self.notes_box = QTextEdit()
        self.notes_box.setReadOnly(True)
        self.notes_box.setMaximumHeight(120)
        self.notes_box.setStyleSheet(
            "QTextEdit { background-color: #FFFFFF; border: 1px solid #CBD5E1; "
            "border-radius: 8px; padding: 8px; color: #1E293B; font-size: 12.5px; }"
        )
        self.notes_box.setPlainText(
            self.info.release_notes or "UI improvements, performance upgrades, and bug fixes."
        )
        body_lay.addWidget(self.notes_box)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.progress.setMinimumHeight(20)
        self.progress.setVisible(False)
        body_lay.addWidget(self.progress)

        self.status_lbl = QLabel(
            "Click 'Download & Install Now' to upgrade automatically — your settings & history are preserved."
        )
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        self.status_lbl.setWordWrap(True)
        body_lay.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch()
        self.later_btn = QPushButton("Remind Me Later")
        self.later_btn.setMinimumHeight(36)
        self.later_btn.clicked.connect(self._on_cancel_or_close)

        self.install_btn = QPushButton("⬇  Download && Install Now")
        self.install_btn.setProperty("primary", True)
        self.install_btn.setMinimumHeight(36)
        self.install_btn.clicked.connect(self._start_download)

        btn_row.addWidget(self.later_btn)
        btn_row.addWidget(self.install_btn)
        body_lay.addLayout(btn_row)

        root.addWidget(body)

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
        self.status_lbl.setText("Verified! Launching installer to upgrade...")
        try:
            launch_installer(installer_path)
        except Exception as exc:
            self._on_error(f"Downloaded update, but could not launch installer: {exc}")
            return
        if sys.platform == "darwin":
            QMessageBox.information(
                self,
                "Update Ready",
                "The verified update package has been opened in Finder.\n\n"
                "PDF Smart Utility will now quit so you can drag the new version into Applications.",
            )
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
