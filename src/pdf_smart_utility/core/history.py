"""Local SQLite processing history store.

Privacy guarantee:
- Stores ONLY operational metadata (file name, sizes, type, timestamp, status, output path).
- NEVER stores PDF contents, passwords, or extracted table text.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from pdf_smart_utility.config import get_history_db_path
from pdf_smart_utility.core.models import DashboardStats, HistoryRecord


class HistoryStore:
    """Thread-safe local SQLite store for processing history."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_history_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processing_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_name TEXT NOT NULL,
                    original_size_bytes INTEGER NOT NULL DEFAULT 0,
                    output_size_bytes INTEGER NOT NULL DEFAULT 0,
                    processing_type TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    output_location TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.commit()

    def add_record(
        self,
        file_name: str,
        original_size_bytes: int,
        processing_type: str,
        status: str,
        output_location: str = "",
        output_size_bytes: int = 0,
        details: str = "",
    ) -> int:
        """Insert a metadata-only processing record and return its row ID."""
        # Always store basename only for file_name
        safe_name = Path(file_name).name
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO processing_history (
                    file_name,
                    original_size_bytes,
                    output_size_bytes,
                    processing_type,
                    processed_at,
                    status,
                    output_location,
                    details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    safe_name,
                    max(0, int(original_size_bytes)),
                    max(0, int(output_size_bytes)),
                    str(processing_type),
                    timestamp,
                    str(status),
                    str(output_location),
                    str(details)[:300],
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_records(self, limit: int = 500, processing_type: str | None = None) -> list[HistoryRecord]:
        """Return processing history records ordered newest-first."""
        with self._connect() as conn:
            if processing_type and processing_type != "All":
                rows = conn.execute(
                    """
                    SELECT * FROM processing_history
                    WHERE processing_type = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (processing_type, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM processing_history
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()

        return [
            HistoryRecord(
                id=row["id"],
                file_name=row["file_name"],
                original_size_bytes=row["original_size_bytes"],
                output_size_bytes=row["output_size_bytes"],
                processing_type=row["processing_type"],
                processed_at=row["processed_at"],
                status=row["status"],
                output_location=row["output_location"],
                details=row["details"],
            )
            for row in rows
        ]

    def get_dashboard_stats(self) -> DashboardStats:
        """Compute aggregate dashboard metrics from local history."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_files,
                    SUM(CASE WHEN processing_type IN ('PDF to Excel', 'PDF to Word') AND status = 'Success' THEN 1 ELSE 0 END) AS total_converted,
                    SUM(CASE WHEN processing_type = 'PDF Compress' AND status = 'Success' THEN 1 ELSE 0 END) AS total_compressed,
                    SUM(
                        CASE
                            WHEN processing_type = 'PDF Compress'
                                 AND status = 'Success'
                                 AND original_size_bytes > output_size_bytes
                            THEN (original_size_bytes - output_size_bytes)
                            ELSE 0
                        END
                    ) AS total_saved
                FROM processing_history
                """
            ).fetchone()

        if row is None:
            return DashboardStats()
        return DashboardStats(
            total_files_processed=int(row["total_files"] or 0),
            total_pdfs_converted=int(row["total_converted"] or 0),
            total_pdfs_compressed=int(row["total_compressed"] or 0),
            total_storage_saved_bytes=int(row["total_saved"] or 0),
        )

    def clear_history(self) -> None:
        """Delete all history records and vacuum the SQLite file."""
        with self._connect() as conn:
            conn.execute("DELETE FROM processing_history")
            conn.commit()
            conn.execute("VACUUM")
