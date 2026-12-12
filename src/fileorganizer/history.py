"""Local move history used by the Undo action.

History is intentionally independent of the FreelanceDashboard database so
undo continues to work when the dashboard link is disabled. It also stores a
persistent exclusion for every undone file so the watcher does not immediately
move the restored file again.

A move is recorded as ``PENDING`` *before* the file is moved. If the process
crashes during the move, the row still identifies both paths and can be
undone. The row is changed to ``MOVED`` only after the move succeeds.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import threading
import time
import weakref
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

from .app_paths import backups_dir, legacy_backups_dirs
from .logger_setup import get_logger
from .safe_move import move_no_overwrite, remove_file

logger = get_logger()

MAX_HISTORY_ROWS = 1000
UNDOABLE_STATUSES = {"MOVED", "MISSING", "CHANGED", "PENDING"}
FINGERPRINT_CHUNK_BYTES = 256 * 1024
ORPHAN_BACKUP_RETENTION_SECONDS = 30 * 24 * 60 * 60
# At the 30-second dashboard retry interval this is about thirty days. The
# queue must not grow forever, but it should survive a long holiday, an
# extended outage, or a disconnected drive without silently losing documents.
MAX_DASHBOARD_RETRY_ATTEMPTS = 86_400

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
    undone_at DATETIME,
    file_size INTEGER,
    mtime_ns INTEGER,
    backup_path TEXT,
    backup_size INTEGER,
    backup_mtime_ns INTEGER,
    backup_sha256 TEXT,
    backup_created_at REAL,
    dashboard_row_id INTEGER,
    dashboard_pending INTEGER NOT NULL DEFAULT 0,
    dashboard_lost INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_move_history_moved_at
    ON move_history(moved_at DESC);

CREATE TABLE IF NOT EXISTS sort_exclusions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    path_key TEXT NOT NULL UNIQUE,
    file_size INTEGER,
    mtime_ns INTEGER,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sort_exclusions_key
    ON sort_exclusions(path_key);

CREATE TABLE IF NOT EXISTS dashboard_retry (
    history_id INTEGER PRIMARY KEY,
    project_id INTEGER,
    client_id INTEGER,
    file_name TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    category TEXT NOT NULL,
    file_type TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS orphan_backups (
    path_key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    first_seen_at REAL NOT NULL,
    file_size INTEGER,
    mtime_ns INTEGER,
    sha256 TEXT
);
"""


class UndoResult(NamedTuple):
    """Result of an undo attempt.

    A named tuple keeps the historical ``(success, message)`` unpacking API
    while giving the UI a stable status code instead of parsing message text.
    """

    success: bool
    message: str
    status: str = ""


class DashboardFailureResult(NamedTuple):
    """Outcome of recording one dashboard-insert failure."""

    queued: bool
    attempts: int
    dropped: bool = False


def path_key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


class _ConnectionHolder:
    """Own one thread's SQLite connection and close it when the thread ends.

    The connection itself cannot be weakly referenced, so a small holder is
    kept in thread-local storage. When the thread exits, Python clears its
    thread-local values, the holder is collected, and ``__del__`` closes the
    connection without requiring every caller to remember a cleanup method.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.closed = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with contextlib.suppress(Exception):
            self.connection.close()

    def __del__(self) -> None:
        self.close()


class MoveHistory:
    def __init__(
        self,
        db_path: str | os.PathLike,
        max_rows: int = MAX_HISTORY_ROWS,
    ) -> None:
        self.db_path = os.fspath(db_path)
        self.max_rows = max(1, int(max_rows))
        self._local = threading.local()
        self.last_error = ""
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._connections: weakref.WeakSet[_ConnectionHolder] = weakref.WeakSet()
        self._connections_lock = threading.Lock()
        self._ensure_schema()

    @property
    def last_error(self) -> str:
        return getattr(self._local, "last_error", "")

    @last_error.setter
    def last_error(self, value: str) -> None:
        self._local.last_error = value

    # ---- connection management -----------------------------------------
    def _get_connection(self) -> sqlite3.Connection:
        """Return this thread's reusable connection.

        SQLite connections must not be shared between threads, but opening a
        fresh one for every history row and every exclusion check was wasteful
        and could stall on a busy disk. One connection per thread keeps the
        existing thread-safety while avoiding repeated open/close cycles.
        check_same_thread=False allows clean closure across threads on shutdown.
        """
        holder = getattr(self._local, "holder", None)
        if holder is not None and not holder.closed:
            return holder.connection

        connection = sqlite3.connect(
            self.db_path, timeout=10.0, check_same_thread=False
        )
        try:
            connection.execute("PRAGMA journal_mode=WAL;")
            connection.execute("PRAGMA busy_timeout = 5000;")
            connection.row_factory = sqlite3.Row
        except Exception:
            connection.close()
            raise
        holder = _ConnectionHolder(connection)
        self._local.holder = holder
        with self._connections_lock:
            self._connections.add(holder)
        return connection

    def close_thread_connection(self) -> None:
        """Close this thread's reusable connection, if one was opened."""
        holder = getattr(self._local, "holder", None)
        if holder is None:
            return
        self._local.holder = None
        holder.close()
        with self._connections_lock:
            self._connections.discard(holder)

    def _reset_connection(self) -> None:
        self.close_thread_connection()

    def close(self) -> None:
        """Close all thread connections. Used by tests and app shutdown."""
        self.close_thread_connection()
        with self._connections_lock:
            holders = list(self._connections)
            self._connections.clear()
        for holder in holders:
            holder.close()

    def _ensure_schema(self) -> None:
        try:
            connection = self._get_connection()
            connection.executescript(SCHEMA)
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(move_history)")
            }
            additions = {
                "file_size": "INTEGER",
                "mtime_ns": "INTEGER",
                "backup_path": "TEXT",
                "backup_size": "INTEGER",
                "backup_mtime_ns": "INTEGER",
                "backup_sha256": "TEXT",
                "backup_created_at": "REAL",
                "dashboard_row_id": "INTEGER",
                "dashboard_pending": "INTEGER NOT NULL DEFAULT 0",
                "dashboard_lost": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, kind in additions.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE move_history ADD COLUMN {name} {kind}"
                    )
            # Older rows already identify when the move (and therefore the
            # overwrite backup) was started. Seed the dedicated timestamp so
            # orphan cleanup can age existing backups without trusting file
            # system timestamps.
            connection.execute(
                "UPDATE move_history SET backup_created_at = "
                "CAST(strftime('%s', moved_at) AS REAL) "
                "WHERE backup_created_at IS NULL "
                "AND backup_path IS NOT NULL AND backup_path != ''"
            )
            retry_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(dashboard_retry)")
            }
            retry_additions = {
                "attempts": "INTEGER NOT NULL DEFAULT 0",
                "last_error": "TEXT",
            }
            for name, kind in retry_additions.items():
                if name not in retry_columns:
                    connection.execute(
                        f"ALTER TABLE dashboard_retry ADD COLUMN {name} {kind}"
                    )
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Move history is unavailable: {error}"
            logger.error(f"Failed to ensure move-history schema: {error}")

    @staticmethod
    def _file_fingerprint(path: str | os.PathLike) -> str | None:
        """Hash every byte so backup verification detects edits anywhere."""
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as source:
                for chunk in iter(
                    lambda: source.read(FINGERPRINT_CHUNK_BYTES), b""
                ):
                    digest.update(chunk)
        except OSError:
            return None
        return digest.hexdigest()

    @staticmethod
    def _file_signature(
        path: str | os.PathLike,
    ) -> tuple[int | None, int | None]:
        try:
            stat_result = os.stat(path)
        except OSError:
            return None, None
        return stat_result.st_size, stat_result.st_mtime_ns

    def _backup_changed(
        self,
        row: sqlite3.Row,
        backup: str | os.PathLike,
    ) -> bool:
        stored_size = row["backup_size"]
        stored_mtime = row["backup_mtime_ns"]
        current_size, current_mtime = self._file_signature(backup)
        if (
            stored_size is None
            or stored_mtime is None
            or current_size is None
            or current_mtime is None
            or current_size != stored_size
            or current_mtime != stored_mtime
        ):
            return True
        stored_fingerprint = row["backup_sha256"]
        if stored_fingerprint is None:
            # Rows created before fingerprints were stored can still be
            # verified by their size and modification time.
            return False
        return self._file_fingerprint(backup) != stored_fingerprint

    # ---- exclusions ------------------------------------------------------
    def _remove_exclusion(
        self,
        connection: sqlite3.Connection,
        path: str | os.PathLike,
    ) -> None:
        connection.execute(
            "DELETE FROM sort_exclusions WHERE path_key = ?",
            (path_key(path),),
        )

    def _write_exclusion(
        self,
        connection: sqlite3.Connection,
        path: str | os.PathLike,
        file_size: int | None,
        mtime_ns: int | None,
    ) -> None:
        key = path_key(path)
        connection.execute("DELETE FROM sort_exclusions WHERE path_key = ?", (key,))
        connection.execute(
            """
            INSERT INTO sort_exclusions (path, path_key, file_size, mtime_ns)
            VALUES (?, ?, ?, ?)
            """,
            (str(path), key, file_size, mtime_ns),
        )

    def _add_exclusion(
        self,
        connection: sqlite3.Connection,
        path: str | os.PathLike,
    ) -> None:
        file_size, mtime_ns = self._file_signature(path)
        self._write_exclusion(connection, path, file_size, mtime_ns)

    def _read_exclusion(
        self,
        connection: sqlite3.Connection,
        path: str | os.PathLike,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM sort_exclusions WHERE path_key = ?",
            (path_key(path),),
        ).fetchone()

    def _restore_exclusion(
        self,
        connection: sqlite3.Connection,
        path: str | os.PathLike,
        row: sqlite3.Row | None,
    ) -> None:
        if row is None:
            self._remove_exclusion(connection, path)
            return
        self._write_exclusion(
            connection,
            path,
            row["file_size"],
            row["mtime_ns"],
        )

    def exclude_path(self, path: str | os.PathLike) -> bool:
        """Persistently leave this file alone until it changes."""
        return self.exclude_paths([path])

    def exclude_signatures(
        self,
        entries: Iterable[tuple[str | os.PathLike, int | None, int | None]],
    ) -> bool:
        """Persistently leave several pre-scanned files alone in one transaction."""
        try:
            connection = self._get_connection()
            for path, file_size, mtime_ns in entries:
                self._write_exclusion(connection, path, file_size, mtime_ns)
            connection.commit()
            self.last_error = ""
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be saved: {error}"
            logger.error(f"Failed to exclude pre-scanned files from sorting: {error}")
            self._reset_connection()
            return False

    def exclude_paths(
        self,
        paths: Iterable[str | os.PathLike],
    ) -> bool:
        """Persistently leave several files alone in one transaction."""
        items: list[tuple[str | os.PathLike, int | None, int | None]] = []
        for path in paths:
            file_size, mtime_ns = self._file_signature(path)
            items.append((path, file_size, mtime_ns))
        return self.exclude_signatures(items)

    def clear_exclusion(self, path: str | os.PathLike) -> bool:
        try:
            connection = self._get_connection()
            self._remove_exclusion(connection, path)
            connection.commit()
            self.last_error = ""
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be updated: {error}"
            logger.error(f"Failed to clear exclusion for '{path}': {error}")
            self._reset_connection()
            return False

    def exclusion_count(self) -> int:
        """Return the number of currently persisted sort exclusions."""
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT COUNT(*) FROM sort_exclusions"
            ).fetchone()
            self.last_error = ""
            return int(row[0]) if row else 0
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be counted: {error}"
            logger.error(self.last_error)
            self._reset_connection()
            return 0

    def clear_all_exclusions(self) -> int:
        try:
            connection = self._get_connection()
            cursor = connection.execute("DELETE FROM sort_exclusions")
            connection.commit()
            self.last_error = ""
            return cursor.rowcount
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be cleared: {error}"
            logger.error(f"Failed to clear sort exclusions: {error}")
            self._reset_connection()
            return 0

    def is_excluded(self, path: str | os.PathLike) -> bool:
        """True when an undone file is still unchanged at its old path.

        A database failure returns True (leave the file where it is) instead
        of False. Moving a file whose exclusion state is unknown could repeat
        the exact undo loop this table exists to prevent.
        """
        try:
            connection = self._get_connection()
            row = self._read_exclusion(connection, path)
            if row is None:
                self.last_error = ""
                return False

            current_size, current_mtime = self._file_signature(path)
            if current_size is None:
                # The restored file is temporarily missing (for example a
                # disconnected drive). Keep the exclusion for when it
                # comes back.
                self.last_error = ""
                return True

            stored_size = row["file_size"]
            stored_mtime = row["mtime_ns"]
            if (
                stored_size is not None
                and stored_mtime is not None
                and (
                    stored_size != current_size
                    or stored_mtime != current_mtime
                )
            ):
                # The file changed, so it is a new version the user wants
                # organized again.
                self._remove_exclusion(connection, path)
                connection.commit()
                self.last_error = ""
                return False
            self.last_error = ""
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be read: {error}"
            logger.error(f"Failed to check sort exclusion for '{path}': {error}")
            self._reset_connection()
            return True

    # ---- move records ----------------------------------------------------
    def begin_move(
        self,
        source_path: str,
        dest_path: str,
        base_category: str = "",
        file_type: str = "",
    ) -> int | None:
        """Insert a PENDING row before the file is moved.

        The row contains enough information to undo the move even if the
        process stops before ``complete_move`` runs.
        """
        try:
            connection = self._get_connection()
            cursor = connection.execute(
                """
                INSERT INTO move_history
                    (source_path, dest_path, file_name, base_category,
                     file_type, status)
                VALUES (?, ?, ?, ?, ?, 'PENDING')
                """,
                (
                    str(source_path),
                    str(dest_path),
                    Path(source_path).name,
                    base_category,
                    file_type,
                ),
            )
            connection.commit()
            self.last_error = ""
            return int(cursor.lastrowid) if cursor.lastrowid else None
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"The move history could not be written: {error}"
            logger.error(f"Failed to begin move '{source_path}': {error}")
            self._reset_connection()
            return None

    def record_backup(
        self,
        record_id: int,
        backup_path: str,
        original_path: str,
    ) -> bool:
        """Record the planned backup path and original file signature."""
        file_size, mtime_ns = self._file_signature(original_path)
        file_fingerprint = self._file_fingerprint(original_path)
        try:
            connection = self._get_connection()
            connection.execute(
                """
                UPDATE move_history
                SET backup_path = ?, backup_size = ?, backup_mtime_ns = ?,
                    backup_sha256 = ?, backup_created_at = ?
                WHERE id = ?
                """,
                (
                    str(backup_path),
                    file_size,
                    mtime_ns,
                    file_fingerprint,
                    time.time(),
                    record_id,
                ),
            )
            connection.commit()
            self.last_error = ""
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"The overwrite backup could not be recorded: {error}"
            logger.warning(f"Could not record backup for move {record_id}: {error}")
            self._reset_connection()
            return False

    def complete_move(
        self,
        record_id: int,
        dest_path: str,
        backup_path: str | None = None,
    ) -> bool:
        """Mark a pre-recorded move as MOVED and store its file signature."""
        file_size, mtime_ns = self._file_signature(dest_path)
        backup_size, backup_mtime = (
            self._file_signature(backup_path) if backup_path else (None, None)
        )
        try:
            connection = self._get_connection()
            connection.execute(
                """
                UPDATE move_history
                SET dest_path = ?, status = 'MOVED', file_size = ?,
                    mtime_ns = ?, backup_path = COALESCE(?, backup_path),
                    backup_size = COALESCE(?, backup_size),
                    backup_mtime_ns = COALESCE(?, backup_mtime_ns),
                    backup_created_at = COALESCE(?, backup_created_at)
                WHERE id = ?
                """,
                (
                    str(dest_path),
                    file_size,
                    mtime_ns,
                    backup_path,
                    backup_size,
                    backup_mtime,
                    time.time() if backup_path else None,
                    record_id,
                ),
            )
            connection.commit()
            self.last_error = ""
            self.prune()
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"The move history could not be completed: {error}"
            logger.error(
                f"Failed to complete move record {record_id} for "
                f"'{dest_path}': {error}"
            )
            self._reset_connection()
            return False

    def cancel_move(self, record_id: int) -> bool:
        """Remove a failed PENDING move unless its overwrite backup remains."""
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT backup_path FROM move_history "
                "WHERE id = ? AND status = 'PENDING'",
                (record_id,),
            ).fetchone()
            if row is not None and row["backup_path"] and os.path.isfile(
                row["backup_path"]
            ):
                return True
            connection.execute(
                "DELETE FROM move_history WHERE id = ? AND status = 'PENDING'",
                (record_id,),
            )
            connection.commit()
            return True
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to cancel move record {record_id}: {error}")
            self._reset_connection()
            return False

    def cancel_pending(self, source_path: str) -> None:
        """Remove failed placeholders unless their overwrite backup remains."""
        try:
            connection = self._get_connection()
            rows = connection.execute(
                """
                SELECT id, backup_path FROM move_history
                WHERE status = 'PENDING' AND source_path = ?
                """,
                (str(source_path),),
            ).fetchall()
            for row in rows:
                backup_path = row["backup_path"]
                if backup_path and os.path.isfile(backup_path):
                    continue
                connection.execute(
                    "DELETE FROM move_history WHERE id = ? AND status = 'PENDING'",
                    (row["id"],),
                )
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            logger.error(
                f"Failed to clean up pending move for '{source_path}': {error}"
            )
            self._reset_connection()

    def record_move(
        self,
        source_path: str,
        dest_path: str,
        base_category: str = "",
        file_type: str = "",
        backup_path: str | None = None,
    ) -> int | None:
        """Insert a successful move and return its row id (or None)."""
        record_id = self.begin_move(
            source_path,
            dest_path,
            base_category=base_category,
            file_type=file_type,
        )
        if record_id is None:
            return None
        if not self.complete_move(record_id, dest_path, backup_path=backup_path):
            return None
        return record_id

    def set_dashboard_row(self, record_id: int, dashboard_row_id: int | None) -> bool:
        """Remember which dashboard row belongs to this move."""
        try:
            connection = self._get_connection()
            connection.execute(
                "UPDATE move_history SET dashboard_row_id = ? WHERE id = ?",
                (dashboard_row_id, record_id),
            )
            connection.commit()
            return True
        except (OSError, sqlite3.Error) as error:
            logger.warning(
                f"Could not link move {record_id} to its dashboard row: {error}"
            )
            self._reset_connection()
            return False

    def get(self, record_id: int) -> dict[str, object] | None:
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT * FROM move_history WHERE id = ?",
                (record_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to read move record {record_id}: {error}")
            self._reset_connection()
            return None

    def recent(self, limit: int = 200) -> list[dict[str, object]]:
        try:
            # Normally the table holds at most MAX_HISTORY_ROWS rows, but a
            # modified backup keeps its row beyond the pruning window. Do not
            # hide those rows behind a hard display cap: the Move History
            # dialog must be able to show every retained backup.
            limit = max(1, int(limit))
            connection = self._get_connection()
            rows = connection.execute(
                "SELECT * FROM move_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to read move history: {error}")
            self._reset_connection()
            return []

    def count(self) -> int:
        try:
            connection = self._get_connection()
            row = connection.execute("SELECT COUNT(*) FROM move_history").fetchone()
            return int(row[0]) if row else 0
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to count move history: {error}")
            self._reset_connection()
            return 0

    @staticmethod
    def _discard_dashboard_retry(
        connection: sqlite3.Connection,
        record_id: int,
    ) -> None:
        connection.execute(
            "DELETE FROM dashboard_retry WHERE history_id = ?", (record_id,)
        )
        connection.execute(
            "UPDATE move_history SET dashboard_pending = 0 WHERE id = ?",
            (record_id,),
        )

    def queue_dashboard_log(
        self,
        record_id: int,
        project_id: int,
        client_id: int | None,
        file_name: str,
        dest_path: str,
        category: str,
        file_type: str | None,
    ) -> bool:
        try:
            connection = self._get_connection()
            connection.execute(
                "INSERT OR REPLACE INTO dashboard_retry "
                "(history_id, project_id, client_id, file_name, dest_path, "
                "category, file_type, attempts, last_error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL)",
                (record_id, project_id, client_id, file_name, dest_path, category, file_type),
            )
            connection.execute(
                "UPDATE move_history SET dashboard_pending = 1 WHERE id = ?",
                (record_id,),
            )
            connection.commit()
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Dashboard retry could not be saved: {error}"
            logger.error(self.last_error)
            self._reset_connection()
            return False

    def pending_dashboard_logs(self) -> list[dict[str, Any]]:
        try:
            connection = self._get_connection()
            rows = connection.execute(
                "SELECT r.*, h.status AS move_status "
                "FROM dashboard_retry r "
                "LEFT JOIN move_history h ON h.id = r.history_id "
                "ORDER BY r.history_id"
            ).fetchall()
            return [dict(row) for row in rows]
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Dashboard retries could not be read: {error}"
            logger.error(self.last_error)
            self._reset_connection()
            return []

    def dashboard_lost_count(self) -> int:
        """Return how many moves lost their dashboard entry."""
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT COUNT(*) FROM move_history WHERE dashboard_lost = 1"
            ).fetchone()
            self.last_error = ""
            return int(row[0]) if row else 0
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Dashboard losses could not be counted: {error}"
            logger.error(self.last_error)
            self._reset_connection()
            return 0

    def complete_dashboard_log(self, record_id: int, dashboard_row_id: int) -> bool:
        try:
            connection = self._get_connection()
            cursor = connection.execute(
                "UPDATE move_history SET dashboard_row_id = ?, "
                "dashboard_pending = 0 WHERE id = ? AND status != 'UNDONE'",
                (dashboard_row_id, record_id),
            )
            connection.execute(
                "DELETE FROM dashboard_retry WHERE history_id = ?", (record_id,)
            )
            connection.commit()
            return cursor.rowcount > 0
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Dashboard retry could not be completed: {error}"
            logger.error(self.last_error)
            self._reset_connection()
            return False

    def discard_dashboard_log(self, record_id: int) -> bool:
        """Forget a queued dashboard insert, for example after an undo."""
        try:
            connection = self._get_connection()
            connection.execute(
                "DELETE FROM dashboard_retry WHERE history_id = ?", (record_id,)
            )
            connection.execute(
                "UPDATE move_history SET dashboard_pending = 0 WHERE id = ?",
                (record_id,),
            )
            connection.commit()
            return True
        except (OSError, sqlite3.Error) as error:
            logger.warning(
                "Could not discard queued dashboard log for move %s: %s",
                record_id,
                error,
            )
            self._reset_connection()
            return False

    def fail_dashboard_log(
        self,
        record_id: int,
        error: str,
        permanent: bool = False,
    ) -> DashboardFailureResult:
        """Record one failed dashboard insert and retry transient failures.

        A permanent failure (for example a project row that was deleted) can
        never succeed and is dropped after logging. A temporary failure (the
        dashboard database is locked, offline, or on a disconnected drive) is
        retried every 30 seconds for up to ``MAX_DASHBOARD_RETRY_ATTEMPTS``
        (about thirty days) before it is dropped. The caller is responsible for
        telling the user when a row is lost; the move remains in Move History.
        """
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT attempts FROM dashboard_retry WHERE history_id = ?",
                (record_id,),
            ).fetchone()
            attempts = int(row["attempts"]) + 1 if row is not None else 1
            give_up = permanent or attempts >= MAX_DASHBOARD_RETRY_ATTEMPTS
            if give_up:
                connection.execute(
                    "DELETE FROM dashboard_retry WHERE history_id = ?",
                    (record_id,),
                )
                connection.execute(
                    "UPDATE move_history SET dashboard_pending = 0, "
                    "dashboard_lost = 1 WHERE id = ?",
                    (record_id,),
                )
                reason = "permanent failure" if permanent else "retry limit"
                logger.warning(
                    "Dropped dashboard log for move %s after %s attempt(s) "
                    "(%s): %s",
                    record_id,
                    attempts,
                    reason,
                    error,
                )
            else:
                connection.execute(
                    "UPDATE dashboard_retry SET attempts = ?, last_error = ? "
                    "WHERE history_id = ?",
                    (attempts, error, record_id),
                )
                if attempts == 1 or attempts % 1000 == 0:
                    logger.warning(
                        "Dashboard log for move %s is still queued after %s "
                        "attempt(s): %s",
                        record_id,
                        attempts,
                        error,
                    )
            connection.commit()
            return DashboardFailureResult(not give_up, attempts, give_up)
        except (OSError, sqlite3.Error) as db_error:
            logger.error(
                "Could not record dashboard retry failure for move %s: %s",
                record_id,
                db_error,
            )
            self._reset_connection()
            return DashboardFailureResult(False, 0, False)

    # ---- undo ------------------------------------------------------------
    def undo(self, record_id: int, force: bool = False) -> UndoResult:
        try:
            connection = self._get_connection()
            row = connection.execute(
                "SELECT * FROM move_history WHERE id = ?",
                (record_id,),
            ).fetchone()
            if row is None:
                return UndoResult(False, "Move not found.", "NOT_FOUND")

            if row["status"] == "UNDONE":
                return UndoResult(
                    False, "This move has already been undone.", "UNDONE"
                )
            if row["status"] not in UNDOABLE_STATUSES:
                return UndoResult(
                    False, "This move is unavailable.", "UNAVAILABLE"
                )

            source = Path(row["source_path"])
            destination = Path(row["dest_path"])
            backup_value = row["backup_path"]
            backup = Path(backup_value) if backup_value else None
            backup_exists = backup is not None and backup.is_file()
            interrupted_overwrite = (
                row["status"] == "PENDING"
                and backup_exists
                and source.is_file()
                and not destination.exists()
            )
            if interrupted_overwrite and backup is not None:
                if self._backup_changed(row, backup):
                    return UndoResult(
                        False,
                        "The saved previous destination backup changed since "
                        "it was recorded, so it was not restored. The incoming "
                        f"file is still at '{source}'. The backup remains at "
                        f"'{backup}' for manual review.",
                        "BACKUP_CHANGED",
                    )
                try:
                    move_no_overwrite(backup, destination)
                except OSError as error:
                    logger.error(
                        f"Could not recover interrupted overwrite backup "
                        f"'{backup}': {error}"
                    )
                    return UndoResult(
                        False,
                        f"Could not restore the previous destination: {error}. "
                        "The backup remains available.",
                        "MOVE_FAILED",
                    )
                # The incoming file never left its source during this
                # interrupted overwrite. Exclude it before committing recovery
                # so the watcher cannot immediately repeat the overwrite.
                self._add_exclusion(connection, source)
                self._discard_dashboard_retry(connection, record_id)
                connection.execute(
                    "UPDATE move_history SET status = 'UNDONE', "
                    "undone_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (record_id,),
                )
                connection.commit()
                self.last_error = ""
                return UndoResult(
                    True,
                    f"Restored the previous destination from '{backup.name}'. "
                    f"The incoming file remains at '{source}'.",
                    "UNDONE",
                )

            if (
                row["status"] == "PENDING"
                and not backup_exists
                and source.is_file()
                and not destination.exists()
            ):
                # The process stopped after writing the PENDING row but before
                # the move began. There is nothing to restore, and leaving the
                # row behind would later surface a misleading "Missing" move.
                connection.execute(
                    "DELETE FROM move_history WHERE id = ? AND status = 'PENDING'",
                    (record_id,),
                )
                self._discard_dashboard_retry(connection, record_id)
                connection.commit()
                self.last_error = ""
                return UndoResult(
                    True,
                    "The interrupted move never started, so the file is still "
                    "in its original folder.",
                    "CANCELLED",
                )

            if not destination.is_file():
                if row["status"] != "MISSING":
                    connection.execute(
                        "UPDATE move_history SET status = 'MISSING' WHERE id = ?",
                        (record_id,),
                    )
                    connection.commit()
                return UndoResult(
                    False,
                    "The moved file no longer exists at its destination. "
                    "Reconnect the drive or restore the file, then retry.",
                    "MISSING",
                )

            stored_size = row["file_size"]
            stored_mtime = row["mtime_ns"]
            if stored_size is not None and stored_mtime is not None:
                current_size, current_mtime = self._file_signature(destination)
                if (
                    current_size != stored_size
                    or current_mtime != stored_mtime
                ):
                    connection.execute(
                        "UPDATE move_history SET status = 'CHANGED' WHERE id = ?",
                        (record_id,),
                    )
                    connection.commit()
                    if not force:
                        return UndoResult(
                            False,
                            "The destination file changed since it was moved. "
                            "Select Undo again to confirm moving the changed "
                            "file back to its original location.",
                            "CHANGED",
                        )

            if source.exists():
                return UndoResult(
                    False,
                    "A file already exists at the original location.",
                    "SOURCE_EXISTS",
                )

            if not source.parent.exists():
                return UndoResult(
                    False,
                    "The original folder no longer exists.",
                    "NO_PARENT",
                )

            # Persist the exclusion before restoring the file. If the undo
            # succeeds but the process exits before the history row is
            # updated, the restored file is still protected from re-sorting.
            previous_exclusion = self._read_exclusion(connection, source)
            self._write_exclusion(connection, source, None, None)
            connection.commit()

            try:
                move_no_overwrite(destination, source)
            except FileExistsError:
                self._restore_exclusion(connection, source, previous_exclusion)
                connection.commit()
                return UndoResult(
                    False,
                    "A file already exists at the original location.",
                    "SOURCE_EXISTS",
                )
            except OSError as error:
                self._restore_exclusion(connection, source, previous_exclusion)
                connection.commit()
                logger.error(f"Failed to move file during undo: {error}")
                return UndoResult(
                    False, f"Could not undo the move: {error}", "MOVE_FAILED"
                )

            # Store the restored file's signature so a new version becomes
            # eligible for sorting again.
            self._add_exclusion(connection, source)

            backup_note = ""
            backup_value = row["backup_path"]
            if backup_value:
                backup = Path(backup_value)
                if backup.is_file():
                    if self._backup_changed(row, backup):
                        logger.warning(
                            f"Overwrite backup '{backup}' changed since it was created; "
                            "leaving in place without restoring"
                        )
                        backup_note = " The previous destination file backup was modified and kept in place."
                    elif not destination.exists():
                        try:
                            move_no_overwrite(backup, destination)
                            backup_note = " The previous destination file was restored."
                        except OSError as error:
                            logger.warning(
                                f"Could not restore overwrite backup "
                                f"'{backup}': {error}"
                            )
                            backup_note = (
                                " The previous destination file could not be "
                                "restored; its backup is still available."
                            )
                    else:
                        backup_note = (
                            " The previous destination file backup is still "
                            "available."
                        )
                else:
                    backup_note = (
                        " The file that was overwritten has no backup."
                    )

            self._discard_dashboard_retry(connection, record_id)
            connection.execute(
                """
                UPDATE move_history
                SET status = 'UNDONE', undone_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (record_id,),
            )
            connection.commit()
            self.last_error = ""
            return UndoResult(
                True,
                f"Restored '{source.name}' to its original folder.{backup_note}",
                "UNDONE",
            )
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to undo move {record_id}: {error}")
            self._reset_connection()
            return UndoResult(
                False, f"Could not undo the move: {error}", "ERROR"
            )

    # ---- pruning ---------------------------------------------------------
    def prune(self) -> None:
        """Discard old rows once their overwrite backups can be removed.

        A row whose backup was modified after it was recorded is kept visible.
        Deleting that row would leave the backup behind as an anonymous orphan
        that the retention cleanup could later remove, even though it was
        deliberately preserved for manual review. Rows with queued dashboard
        inserts are also retained so those documents can still appear when the
        dashboard comes back.
        """
        try:
            connection = self._get_connection()
            rows = connection.execute(
                """
                SELECT h.id, h.backup_path, h.backup_size, h.backup_mtime_ns,
                       h.backup_sha256, h.dashboard_pending,
                       EXISTS(
                           SELECT 1 FROM dashboard_retry r
                           WHERE r.history_id = h.id
                       ) AS has_dashboard_retry
                FROM move_history h
                WHERE h.id NOT IN (
                    SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            ).fetchall()
            if not rows:
                return
            removable_ids: list[int] = []
            for row in rows:
                if row["dashboard_pending"] or row["has_dashboard_retry"]:
                    # A queued dashboard insert still needs its move row for
                    # status checks and its backup for undo. Pruning it would
                    # silently drop the document when the dashboard returns.
                    logger.info(
                        "Keeping expired history row %s until its queued "
                        "dashboard insert completes",
                        row["id"],
                    )
                    continue
                backup_value = row["backup_path"]
                if backup_value:
                    backup = Path(backup_value)
                    if backup.is_file():
                        if self._backup_changed(row, backup):
                            logger.warning(
                                "Keeping expired history row %s: its backup "
                                "'%s' was modified and remains available for "
                                "review",
                                row["id"],
                                backup,
                            )
                            continue
                        try:
                            remove_file(backup)
                        except OSError as error:
                            logger.warning(
                                "Keeping expired history row %s because its "
                                "backup '%s' could not be removed: %s",
                                row["id"],
                                backup,
                                error,
                            )
                            continue
                        with contextlib.suppress(OSError):
                            backup.parent.rmdir()
                removable_ids.append(int(row["id"]))
            if not removable_ids:
                return
            connection.executemany(
                "DELETE FROM move_history WHERE id = ?",
                [(record_id,) for record_id in removable_ids],
            )
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to prune move history: {error}")
            self._reset_connection()

    def cleanup_orphan_backups(
        self,
        max_age_seconds: int = ORPHAN_BACKUP_RETENTION_SECONDS,
        roots: Iterable[str | os.PathLike] | None = None,
    ) -> int:
        """Remove backups that have stayed unreferenced for the retention period.

        Orphans can be left behind by a crash between moving the destination
        and recording the move. A backup recorded in move history carries the
        time it was created, so an interrupted overwrite that never completed
        is removed after that timestamp is older than the retention period.
        Backups with no history row at all start their clock when the app first
        observes them. File creation and modification times are not used: a
        rename on Windows preserves them, so an old original file could
        otherwise be deleted at the next startup. If an orphan is modified, its
        retention clock starts again.
        """
        now = time.time()
        try:
            connection = self._get_connection()
            referenced = {
                path_key(row["backup_path"])
                for row in connection.execute(
                    "SELECT backup_path FROM move_history "
                    "WHERE backup_path IS NOT NULL AND backup_path != '' "
                    "AND status != 'PENDING'"
                )
            }
            # A PENDING row means the app stopped during the move. The backup
            # is still undoable, but after the retention period it is just an
            # abandoned copy. Its recorded creation time is authoritative.
            pending = {
                path_key(row["backup_path"]): row
                for row in connection.execute(
                    "SELECT id, backup_path, backup_size, backup_mtime_ns, "
                    "backup_sha256, backup_created_at FROM move_history "
                    "WHERE status = 'PENDING' AND backup_path IS NOT NULL "
                    "AND backup_path != ''"
                )
            }
            tracked = {
                str(row["path_key"]): row
                for row in connection.execute("SELECT * FROM orphan_backups")
            }
        except (OSError, sqlite3.Error) as error:
            logger.error("Could not list referenced backups: %s", error)
            self._reset_connection()
            return 0

        if roots is None:
            roots = (backups_dir(), *legacy_backups_dirs())
        searched: set[str] = set()
        removed = 0
        for root_value in roots:
            root = Path(root_value)
            root_key = path_key(root)
            if root_key in searched or not root.is_dir():
                continue
            searched.add(root_key)
            try:
                paths = list(root.rglob("*"))
            except OSError as error:
                logger.warning(
                    "Could not scan backup folder '%s': %s", root, error
                )
                continue
            for path in paths:
                if not path.is_file():
                    continue
                key = path_key(path)
                tracked_row = tracked.get(key)
                pending_row = pending.get(key)
                if (
                    pending_row is not None
                    and pending_row["backup_created_at"] is not None
                ):
                    created_at = pending_row["backup_created_at"]
                    if now - float(created_at) >= max_age_seconds:
                        if self._backup_changed(pending_row, path):
                            logger.info(
                                "Keeping modified interrupted-move backup "
                                "'%s' for review",
                                path,
                            )
                            continue
                        try:
                            remove_file(path)
                        except OSError as error:
                            logger.warning(
                                "Could not remove interrupted-move backup "
                                "'%s': %s",
                                path,
                                error,
                            )
                            continue
                        connection.execute(
                            "UPDATE move_history SET backup_path = NULL, "
                            "backup_size = NULL, backup_mtime_ns = NULL, "
                            "backup_sha256 = NULL, backup_created_at = NULL "
                            "WHERE id = ?",
                            (int(pending_row["id"]),),
                        )
                        connection.execute(
                            "DELETE FROM orphan_backups WHERE path_key = ?",
                            (key,),
                        )
                        connection.commit()
                        tracked.pop(key, None)
                        removed += 1
                        logger.warning(
                            "Removed abandoned overwrite backup '%s' from an "
                            "interrupted move",
                            path,
                        )
                        continue
                    # A recent or unverifiable interrupted backup is still
                    # useful for undo. Leave it alone.
                    continue
                if key in referenced:
                    if tracked_row is not None:
                        connection.execute(
                            "DELETE FROM orphan_backups WHERE path_key = ?",
                            (key,),
                        )
                        connection.commit()
                        tracked.pop(key, None)
                    continue
                try:
                    stat_result = path.stat()
                except OSError:
                    continue
                if tracked_row is None:
                    # Start the clock now. Never use the file's own timestamps:
                    # a rename preserves the original creation time on Windows.
                    connection.execute(
                        "INSERT OR REPLACE INTO orphan_backups "
                        "(path_key, path, first_seen_at, file_size, mtime_ns, "
                        "sha256) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            key,
                            str(path),
                            now,
                            stat_result.st_size,
                            stat_result.st_mtime_ns,
                            self._file_fingerprint(path),
                        ),
                    )
                    connection.commit()
                    logger.info(
                        "Tracking orphaned backup '%s'; it will be removed "
                        "after the retention period if it stays unchanged",
                        path,
                    )
                    continue
                if (
                    tracked_row["file_size"] != stat_result.st_size
                    or tracked_row["mtime_ns"] != stat_result.st_mtime_ns
                ):
                    connection.execute(
                        "UPDATE orphan_backups SET first_seen_at = ?, "
                        "path = ?, file_size = ?, mtime_ns = ?, sha256 = ? "
                        "WHERE path_key = ?",
                        (
                            now,
                            str(path),
                            stat_result.st_size,
                            stat_result.st_mtime_ns,
                            self._file_fingerprint(path),
                            key,
                        ),
                    )
                    connection.commit()
                    tracked.pop(key, None)
                    logger.warning(
                        "Orphaned backup '%s' changed; restarting its "
                        "retention period",
                        path,
                    )
                    continue
                if now - float(tracked_row["first_seen_at"]) < max_age_seconds:
                    continue
                current_fingerprint = self._file_fingerprint(path)
                stored_fingerprint = tracked_row["sha256"]
                if (
                    current_fingerprint is None
                    or stored_fingerprint is None
                    or current_fingerprint != stored_fingerprint
                ):
                    connection.execute(
                        "UPDATE orphan_backups SET first_seen_at = ?, "
                        "file_size = ?, mtime_ns = ?, sha256 = ? "
                        "WHERE path_key = ?",
                        (
                            now,
                            stat_result.st_size,
                            stat_result.st_mtime_ns,
                            current_fingerprint,
                            key,
                        ),
                    )
                    connection.commit()
                    tracked.pop(key, None)
                    logger.warning(
                        "Orphaned backup '%s' changed or could not be "
                        "verified; its retention period was restarted",
                        path,
                    )
                    continue
                try:
                    remove_file(path)
                except OSError as error:
                    logger.warning(
                        "Could not remove orphaned backup '%s': %s", path, error
                    )
                    continue
                if pending_row is not None:
                    # An older interrupted-move row had no recorded creation
                    # time; clear its stale backup reference now that the
                    # first-seen retention window has expired.
                    connection.execute(
                        "UPDATE move_history SET backup_path = NULL, "
                        "backup_size = NULL, backup_mtime_ns = NULL, "
                        "backup_sha256 = NULL, backup_created_at = NULL "
                        "WHERE id = ?",
                        (int(pending_row["id"]),),
                    )
                connection.execute(
                    "DELETE FROM orphan_backups WHERE path_key = ?", (key,)
                )
                connection.commit()
                tracked.pop(key, None)
                removed += 1
                logger.warning("Removed orphaned overwrite backup '%s'", path)
            for folder in sorted(
                (item for item in paths if item.is_dir()),
                key=lambda item: len(item.parts),
                reverse=True,
            ):
                with contextlib.suppress(OSError):
                    folder.rmdir()
        try:
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            logger.error("Could not save orphan-backup cleanup state: %s", error)
            self._reset_connection()
        return removed
