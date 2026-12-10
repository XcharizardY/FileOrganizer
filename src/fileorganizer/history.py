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

from .app_paths import backups_dir, legacy_backups_dir
from .logger_setup import get_logger
from .safe_move import move_no_overwrite, remove_file

logger = get_logger()

MAX_HISTORY_ROWS = 1000
UNDOABLE_STATUSES = {"MOVED", "MISSING", "CHANGED", "PENDING"}
FINGERPRINT_CHUNK_BYTES = 256 * 1024
ORPHAN_BACKUP_RETENTION_SECONDS = 30 * 24 * 60 * 60
MAX_DASHBOARD_RETRY_ATTEMPTS = 5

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
    dashboard_row_id INTEGER,
    dashboard_pending INTEGER NOT NULL DEFAULT 0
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
"""


class UndoResult(NamedTuple):
    """Result of an undo attempt.

    A named tuple keeps the historical ``(success, message)`` unpacking API
    while giving the UI a stable status code instead of parsing message text.
    """

    success: bool
    message: str
    status: str = ""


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
                "dashboard_row_id": "INTEGER",
                "dashboard_pending": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, kind in additions.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE move_history ADD COLUMN {name} {kind}"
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
        """Return a cheap fingerprint for a backup file.

        Reading very large media files end-to-end three times made overwrites
        stall the watcher. Hashing the first and last 256 KiB still detects a
        replaced or edited file (including one with restored metadata) while
        keeping the work bounded.
        """
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as source:
                head = source.read(FINGERPRINT_CHUNK_BYTES)
                digest.update(head)
                try:
                    source.seek(-FINGERPRINT_CHUNK_BYTES, os.SEEK_END)
                except OSError:
                    tail = b""
                else:
                    tail = source.read(FINGERPRINT_CHUNK_BYTES)
                if tail and tail != head:
                    digest.update(tail)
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
                    backup_sha256 = ?
                WHERE id = ?
                """,
                (str(backup_path), file_size, mtime_ns, file_fingerprint, record_id),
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
                    backup_mtime_ns = COALESCE(?, backup_mtime_ns)
                WHERE id = ?
                """,
                (
                    str(dest_path),
                    file_size,
                    mtime_ns,
                    backup_path,
                    backup_size,
                    backup_mtime,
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
            limit = max(1, min(1000, int(limit)))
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
    ) -> bool:
        """Record one failed dashboard insert and stop blocking newer rows.

        A permanent failure (for example a project that no longer exists) is
        dropped immediately. Transient failures are retried a few times before
        being dropped so one bad row cannot block the queue forever.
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
                    "UPDATE move_history SET dashboard_pending = 0 WHERE id = ?",
                    (record_id,),
                )
                logger.warning(
                    "Dropped dashboard log for move %s after %s attempt(s): %s",
                    record_id,
                    attempts,
                    error,
                )
            else:
                connection.execute(
                    "UPDATE dashboard_retry SET attempts = ?, last_error = ? "
                    "WHERE history_id = ?",
                    (attempts, error, record_id),
                )
            connection.commit()
            return not give_up
        except (OSError, sqlite3.Error) as db_error:
            logger.error(
                "Could not record dashboard retry failure for move %s: %s",
                record_id,
                db_error,
            )
            self._reset_connection()
            return False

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
    def _remove_pruned_backup(self, row: sqlite3.Row) -> None:
        backup_value = row["backup_path"]
        if not backup_value:
            return
        backup = Path(backup_value)
        if not backup.is_file():
            return
        if self._backup_changed(row, backup):
            logger.warning(
                "Not removing expired history backup '%s': the file was "
                "modified since it was backed up",
                backup,
            )
            return
        logger.warning(
            "Removing expired history backup after %s moves: '%s'",
            self.max_rows,
            backup,
        )
        try:
            remove_file(backup)
        except OSError as error:
            logger.warning("Could not remove expired backup '%s': %s", backup, error)
            return
        with contextlib.suppress(OSError):
            backup.parent.rmdir()

    def prune(self) -> None:
        """Discard rows older than ``max_rows`` and their overwrite backups.

        Rows must stay visible whenever their backup is still on disk; keeping
        an undoable backup attached to a hidden row makes it impossible to
        find again. Expired backups are removed with the row after verifying
        that the file still matches the signature recorded before the move.
        """
        try:
            connection = self._get_connection()
            rows = connection.execute(
                """
                SELECT id, backup_path, backup_size, backup_mtime_ns,
                       backup_sha256
                FROM move_history
                WHERE id NOT IN (
                    SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            ).fetchall()
            if not rows:
                return
            connection.executemany(
                "DELETE FROM move_history WHERE id = ?",
                [(row["id"],) for row in rows],
            )
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to prune move history: {error}")
            self._reset_connection()
            return

        for row in rows:
            self._remove_pruned_backup(row)

    def cleanup_orphan_backups(
        self,
        max_age_seconds: int = ORPHAN_BACKUP_RETENTION_SECONDS,
        roots: Iterable[str | os.PathLike] | None = None,
    ) -> int:
        """Remove backup files that no history row references.

        Orphans can be left behind by a crash between moving the destination
        and recording the move. They are only removed after the retention
        period, using the file's creation/change time rather than its mtime
        (the original file may be years old).
        """
        try:
            connection = self._get_connection()
            referenced = {
                path_key(row["backup_path"])
                for row in connection.execute(
                    "SELECT backup_path FROM move_history "
                    "WHERE backup_path IS NOT NULL AND backup_path != ''"
                )
            }
        except (OSError, sqlite3.Error) as error:
            logger.error("Could not list referenced backups: %s", error)
            self._reset_connection()
            return 0

        if roots is None:
            roots = (backups_dir(), legacy_backups_dir())
        searched: set[str] = set()
        removed = 0
        for root_value in roots:
            root = Path(root_value)
            root_key = path_key(root)
            if root_key in searched or not root.is_dir():
                continue
            searched.add(root_key)
            for path in root.rglob("*"):
                if not path.is_file() or path_key(path) in referenced:
                    continue
                try:
                    age = time.time() - path.stat().st_ctime
                except OSError:
                    continue
                if age < max_age_seconds:
                    continue
                try:
                    remove_file(path)
                    removed += 1
                    logger.warning("Removed orphaned overwrite backup '%s'", path)
                except OSError as error:
                    logger.warning(
                        "Could not remove orphaned backup '%s': %s", path, error
                    )
            for folder in sorted(
                (item for item in root.rglob("*") if item.is_dir()),
                key=lambda item: len(item.parts),
                reverse=True,
            ):
                with contextlib.suppress(OSError):
                    folder.rmdir()
        return removed
