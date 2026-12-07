"""Local move history used by the Undo action.

History is intentionally independent of the FreelanceDashboard database so
undo continues to work when the dashboard link is disabled.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from logger_setup import get_logger

logger = get_logger()

MAX_HISTORY_ROWS = 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS move_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    moved_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    source_path TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    base_category TEXT,
    file_type TEXT,
    status TEXT NOT NULL DEFAULT 'MOVED',
    undone_at DATETIME
);

CREATE INDEX IF NOT EXISTS idx_move_history_moved_at
    ON move_history(moved_at DESC);
"""


class MoveHistory:
    def __init__(self, db_path: str, max_rows: int = MAX_HISTORY_ROWS):
        self.db_path = os.fspath(db_path)
        self.max_rows = max(1, int(max_rows))
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._ensure_schema()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.row_factory = sqlite3.Row
        except Exception:
            conn.close()
            raise
        return conn

    def _ensure_schema(self) -> None:
        try:
            with closing(self._get_connection()) as conn:
                conn.executescript(SCHEMA)
                conn.commit()
        except Exception as e:
            logger.error(f"Failed to ensure move-history schema: {e}")

    def record_move(
        self,
        source_path: str,
        dest_path: str,
        base_category: str = "",
        file_type: str = "",
    ):
        """Insert a successful move and return its row id (or None)."""
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO move_history
                        (source_path, dest_path, file_name, base_category, file_type, status)
                    VALUES (?, ?, ?, ?, ?, 'MOVED')
                    """,
                    (
                        str(source_path),
                        str(dest_path),
                        Path(source_path).name,
                        base_category,
                        file_type,
                    ),
                )
                conn.commit()
                record_id = cursor.lastrowid
            self.prune()
            return record_id
        except Exception as e:
            logger.error(f"Failed to record move '{source_path}': {e}")
            return None

    def recent(self, limit: int = 200) -> list[dict]:
        try:
            limit = max(1, min(1000, int(limit)))
            with closing(self._get_connection()) as conn:
                rows = conn.execute(
                    "SELECT * FROM move_history ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Failed to read move history: {e}")
            return []

    def undo(self, record_id: int) -> tuple[bool, str]:
        try:
            with closing(self._get_connection()) as conn:
                row = conn.execute(
                    "SELECT * FROM move_history WHERE id = ?",
                    (record_id,),
                ).fetchone()
                if row is None:
                    return False, "Move not found."

                if row["status"] != "MOVED":
                    return False, "This move has already been undone or is unavailable."

                source = Path(row["source_path"])
                destination = Path(row["dest_path"])

                if not destination.is_file():
                    conn.execute(
                        "UPDATE move_history SET status = 'MISSING' WHERE id = ?",
                        (record_id,),
                    )
                    conn.commit()
                    return False, "The moved file no longer exists."

                if source.exists():
                    return False, "A file already exists at the original location."

                if not source.parent.exists():
                    return False, "The original folder no longer exists."

                shutil.move(str(destination), str(source))
                conn.execute(
                    """
                    UPDATE move_history
                    SET status = 'UNDONE', undone_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (record_id,),
                )
                conn.commit()
                return True, f"Restored '{source.name}' to its original folder."
        except Exception as e:
            logger.error(f"Failed to undo move {record_id}: {e}")
            return False, f"Could not undo the move: {e}"

    def prune(self) -> None:
        try:
            with closing(self._get_connection()) as conn:
                conn.execute(
                    """
                    DELETE FROM move_history
                    WHERE id NOT IN (
                        SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (self.max_rows,),
                )
                conn.commit()
        except Exception as e:
            logger.error(f"Failed to prune move history: {e}")
