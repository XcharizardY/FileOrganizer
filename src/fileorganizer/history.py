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
import os
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from .logger_setup import get_logger
from .safe_move import move_no_overwrite, remove_file

logger = get_logger()

MAX_HISTORY_ROWS = 1000
UNDOABLE_STATUSES = {"MOVED", "MISSING", "CHANGED", "PENDING"}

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
    dashboard_row_id INTEGER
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


class MoveHistory:
    def __init__(
        self,
        db_path: str | os.PathLike,
        max_rows: int = MAX_HISTORY_ROWS,
    ) -> None:
        self.db_path = os.fspath(db_path)
        self.max_rows = max(1, int(max_rows))
        self.last_error = ""
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        self._ensure_schema()

    # ---- connection management -----------------------------------------
    def _get_connection(self) -> sqlite3.Connection:
        """Return this thread's reusable connection.

        SQLite connections must not be shared between threads, but opening a
        fresh one for every history row and every exclusion check was wasteful
        and could stall on a busy disk. One connection per thread keeps the
        existing thread-safety while avoiding repeated open/close cycles.
        """
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            return connection

        connection = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            connection.execute("PRAGMA journal_mode=WAL;")
            connection.execute("PRAGMA busy_timeout = 5000;")
            connection.row_factory = sqlite3.Row
        except Exception:
            connection.close()
            raise
        self._local.connection = connection
        with self._connections_lock:
            self._connections.append(connection)
        return connection

    def _reset_connection(self) -> None:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            return
        self._local.connection = None
        with self._connections_lock:
            if connection in self._connections:
                self._connections.remove(connection)
        with contextlib.suppress(sqlite3.Error):
            connection.close()

    def close(self) -> None:
        """Close all thread connections. Used by tests and app shutdown."""
        with self._connections_lock:
            connections = list(self._connections)
            self._connections.clear()
        for connection in connections:
            with contextlib.suppress(sqlite3.Error):
                connection.close()
        self._local.connection = None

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
                "dashboard_row_id": "INTEGER",
            }
            for name, kind in additions.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE move_history ADD COLUMN {name} {kind}"
                    )
            connection.commit()
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Move history is unavailable: {error}"
            logger.error(f"Failed to ensure move-history schema: {error}")

    @staticmethod
    def _file_signature(
        path: str | os.PathLike,
    ) -> tuple[int | None, int | None]:
        try:
            stat_result = os.stat(path)
        except OSError:
            return None, None
        return stat_result.st_size, stat_result.st_mtime_ns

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

    def exclude_paths(
        self,
        paths: Iterable[str | os.PathLike],
    ) -> bool:
        """Persistently leave several files alone in one transaction."""
        try:
            connection = self._get_connection()
            for path in paths:
                self._add_exclusion(connection, path)
            connection.commit()
            self.last_error = ""
            return True
        except (OSError, sqlite3.Error) as error:
            self.last_error = f"Sort exclusions could not be saved: {error}"
            logger.error(f"Failed to exclude files from sorting: {error}")
            self._reset_connection()
            return False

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

    def complete_move(
        self,
        record_id: int,
        dest_path: str,
        backup_path: str | None = None,
    ) -> bool:
        """Mark a pre-recorded move as MOVED and store its file signature."""
        file_size, mtime_ns = self._file_signature(dest_path)
        try:
            connection = self._get_connection()
            connection.execute(
                """
                UPDATE move_history
                SET dest_path = ?, status = 'MOVED', file_size = ?,
                    mtime_ns = ?, backup_path = ?
                WHERE id = ?
                """,
                (str(dest_path), file_size, mtime_ns, backup_path, record_id),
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
        """Remove a PENDING row after the move itself failed."""
        try:
            connection = self._get_connection()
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
        """Remove placeholder rows for a source whose move did not complete."""
        try:
            connection = self._get_connection()
            connection.execute(
                """
                DELETE FROM move_history
                WHERE status = 'PENDING' AND source_path = ?
                """,
                (str(source_path),),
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
                            "The destination file has changed since it was "
                            "moved. Undo cancelled to avoid restoring the "
                            "wrong file. Retry with 'Restore Anyway' if you "
                            "are sure.",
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
                if backup.is_file() and not destination.exists():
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
                elif backup.is_file():
                    backup_note = (
                        " The previous destination file backup is still "
                        "available."
                    )
                else:
                    backup_note = (
                        " The file that was overwritten has no backup."
                    )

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
        try:
            connection = self._get_connection()
            rows = connection.execute(
                """
                SELECT backup_path FROM move_history
                WHERE id NOT IN (
                    SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            ).fetchall()
            connection.execute(
                """
                DELETE FROM move_history
                WHERE id NOT IN (
                    SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            )
            connection.commit()

            for row in rows:
                backup = row["backup_path"]
                if not backup:
                    continue
                try:
                    if os.path.isfile(backup):
                        remove_file(backup)
                except OSError as error:
                    logger.warning(
                        f"Could not remove pruned history backup "
                        f"'{backup}': {error}"
                    )
        except (OSError, sqlite3.Error) as error:
            logger.error(f"Failed to prune move history: {error}")
            self._reset_connection()
