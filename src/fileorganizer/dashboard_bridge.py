"""
DashboardBridge - shared SQLite bridge between FileOrganizer (Python)
and FreelanceDashboard (JavaFX).

The bridge only opens an existing dashboard database. It never creates a new
empty database for a mistyped path, and it leaves the dashboard's journal mode
alone; the JavaFX app owns that database's concurrency settings.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .logger_setup import get_logger

logger = get_logger()

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    client_id INTEGER,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_type TEXT,
    category TEXT,
    status TEXT DEFAULT 'NEW',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL,
    FOREIGN KEY(client_id) REFERENCES clients(id) ON DELETE SET NULL
);
"""


class DashboardBridge:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.last_error = ""
        self.last_error_permanent = False
        if db_path != ":memory:" and not os.path.isfile(db_path):
            raise FileNotFoundError(
                f"Dashboard database does not exist: {db_path}"
            )
        self._ensure_schema()

    @staticmethod
    def _validate_schema(connection: sqlite3.Connection) -> None:
        """Reject unrelated databases before creating our integration table."""
        required_columns = {
            "clients": {"id", "name"},
            "projects": {"id", "name", "client_id", "status"},
        }
        for table, required in required_columns.items():
            rows = connection.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
            columns = {str(row["name"]) for row in rows}
            if not required <= columns:
                missing = ", ".join(sorted(required - columns))
                raise ValueError(
                    "The selected database is not a compatible "
                    f"FreelanceDashboard database: '{table}' is missing "
                    f"required columns ({missing})."
                )

    @classmethod
    def validate_database(cls, db_path: str) -> str | None:
        """Return a user-facing error without modifying the selected database."""
        if not os.path.isfile(db_path):
            return f"Database file does not exist: {db_path}"
        try:
            uri = Path(db_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                connection.row_factory = sqlite3.Row
                cls._validate_schema(connection)
        except (OSError, sqlite3.Error, ValueError) as error:
            return str(error)
        return None

    def _get_connection(self) -> sqlite3.Connection:
        # 10s timeout lets Python wait if the JavaFX app is mid-write.
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.row_factory = sqlite3.Row
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _ensure_schema(self) -> None:
        try:
            with closing(self._get_connection()) as conn:
                self._validate_schema(conn)
                conn.executescript(SCHEMA)
                conn.commit()
        except (sqlite3.Error, ValueError) as e:
            logger.error(f"Failed to ensure dashboard schema: {e}")
            raise ValueError(f"FreelanceDashboard integration is unavailable: {e}") from e

    def get_active_projects(self) -> list[dict[str, object]]:
        """Fetch active projects + client names to match against filenames."""
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.cursor()
                query = """
                    SELECT p.id AS project_id, p.name AS project_name,
                           c.id AS client_id, c.name AS client_name
                    FROM projects p
                    LEFT JOIN clients c ON p.client_id = c.id
                    WHERE COALESCE(p.status, '') != 'Completed'
                """
                return [dict(row) for row in cursor.execute(query).fetchall()]
        except sqlite3.Error as e:
            logger.error(f"Failed to fetch active projects: {e}")
            return []

    def log_document(
        self,
        project_id: int | None,
        client_id: int | None,
        file_name: str,
        dest_path: str,
        category: str,
        file_type: str | None = None,
    ) -> int | None:
        """Insert a routed-file record and return its row id."""
        self.last_error = ""
        self.last_error_permanent = False
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO project_documents
                    (project_id, client_id, file_name, file_path, file_type,
                     category, status)
                    VALUES (?, ?, ?, ?, ?, ?, 'NEW')
                    """,
                    (
                        project_id,
                        client_id,
                        file_name,
                        dest_path,
                        file_type,
                        category,
                    ),
                )
                conn.commit()
                return int(cursor.lastrowid) if cursor.lastrowid else None
        except sqlite3.IntegrityError as e:
            # A deleted project/client or another constraint violation will
            # never succeed on retry. Report it separately so the queue can
            # discard this row and continue with newer documents.
            self.last_error = str(e)
            self.last_error_permanent = True
            logger.warning(f"Dashboard rejected document '{file_name}': {e}")
            return None
        except sqlite3.Error as e:
            self.last_error = str(e)
            logger.error(f"Failed to log document '{file_name}': {e}")
            return None

    def mark_restored(
        self,
        old_dest_path: str,
        new_source_path: str,
        row_id: int | None = None,
    ) -> bool:
        """Point the dashboard row at the restored file after an undo.

        The move history stores the exact ``project_documents`` row id, so a
        later move of a different file with the same path cannot be updated by
        accident. The path-based fallback exists for older history rows.
        """
        try:
            with closing(self._get_connection()) as conn:
                if row_id is not None:
                    cursor = conn.execute(
                        """
                        UPDATE project_documents
                        SET file_path = ?, status = 'RESTORED'
                        WHERE id = ?
                        """,
                        (new_source_path, row_id),
                    )
                    conn.commit()
                    # A zero row count means the stored row id no longer
                    # exists. Do not fall back to a path match: another move
                    # may own that path now.
                    return bool(cursor.rowcount)
                cursor = conn.execute(
                    """
                    UPDATE project_documents
                    SET file_path = ?, status = 'RESTORED'
                    WHERE file_path = ?
                    """,
                    (new_source_path, old_dest_path),
                )
                conn.commit()
                return cursor.rowcount > 0
        except sqlite3.Error as e:
            logger.error(f"Failed to update restored document: {e}")
            return False
