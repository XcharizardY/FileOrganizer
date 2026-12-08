"""Local move history used by the Undo action.

History is intentionally independent of the FreelanceDashboard database so
undo continues to work when the dashboard link is disabled. It also stores a
persistent exclusion for every undone file so the watcher does not immediately
move the restored file again.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from logger_setup import get_logger
from safe_move import move_no_overwrite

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
    undone_at DATETIME,
    file_size INTEGER,
    mtime_ns INTEGER,
    backup_path TEXT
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


def path_key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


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
                columns = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(move_history)")
                }
                if "file_size" not in columns:
                    conn.execute(
                        "ALTER TABLE move_history ADD COLUMN file_size INTEGER"
                    )
                if "mtime_ns" not in columns:
                    conn.execute(
                        "ALTER TABLE move_history ADD COLUMN mtime_ns INTEGER"
                    )
                if "backup_path" not in columns:
                    conn.execute(
                        "ALTER TABLE move_history ADD COLUMN backup_path TEXT"
                    )
                conn.commit()
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to ensure move-history schema: {e}")

    @staticmethod
    def _file_signature(path) -> tuple[int | None, int | None]:
        try:
            stat_result = os.stat(path)
        except OSError:
            return None, None
        return stat_result.st_size, stat_result.st_mtime_ns

    def _remove_exclusion(self, conn: sqlite3.Connection, path) -> None:
        conn.execute(
            "DELETE FROM sort_exclusions WHERE path_key = ?",
            (path_key(path),),
        )

    def _add_exclusion(self, conn: sqlite3.Connection, path) -> None:
        file_size, mtime_ns = self._file_signature(path)
        key = path_key(path)
        conn.execute("DELETE FROM sort_exclusions WHERE path_key = ?", (key,))
        conn.execute(
            """
            INSERT INTO sort_exclusions (path, path_key, file_size, mtime_ns)
            VALUES (?, ?, ?, ?)
            """,
            (str(path), key, file_size, mtime_ns),
        )

    def exclude_path(self, path: str | os.PathLike) -> None:
        """Persistently leave this file alone until it changes."""
        self.exclude_paths([path])

    def exclude_paths(self, paths) -> None:
        """Persistently leave several files alone in one transaction."""
        try:
            with closing(self._get_connection()) as conn:
                for path in paths:
                    self._add_exclusion(conn, path)
                conn.commit()
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to exclude files from sorting: {e}")

    def clear_exclusion(self, path: str | os.PathLike) -> None:
        try:
            with closing(self._get_connection()) as conn:
                self._remove_exclusion(conn, path)
                conn.commit()
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to clear exclusion for '{path}': {e}")

    def clear_all_exclusions(self) -> int:
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.execute("DELETE FROM sort_exclusions")
                conn.commit()
                return cursor.rowcount
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to clear sort exclusions: {e}")
            return 0

    def is_excluded(self, path: str | os.PathLike) -> bool:
        """True when an undone file is still unchanged at its old path."""
        try:
            with closing(self._get_connection()) as conn:
                row = conn.execute(
                    """
                    SELECT file_size, mtime_ns FROM sort_exclusions
                    WHERE path_key = ?
                    """,
                    (path_key(path),),
                ).fetchone()
                if row is None:
                    return False

                current_size, current_mtime = self._file_signature(path)
                if current_size is None:
                    # The restored file is temporarily missing (for example a
                    # disconnected drive). Keep the exclusion for when it
                    # comes back.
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
                    self._remove_exclusion(conn, path)
                    conn.commit()
                    return False
                return True
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to check sort exclusion for '{path}': {e}")
            return False

    def record_move(
        self,
        source_path: str,
        dest_path: str,
        base_category: str = "",
        file_type: str = "",
        backup_path: str | None = None,
    ):
        """Insert a successful move and return its row id (or None)."""
        file_size, mtime_ns = self._file_signature(dest_path)
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO move_history
                        (source_path, dest_path, file_name, base_category,
                         file_type, status, file_size, mtime_ns, backup_path)
                    VALUES (?, ?, ?, ?, ?, 'MOVED', ?, ?, ?)
                    """,
                    (
                        str(source_path),
                        str(dest_path),
                        Path(source_path).name,
                        base_category,
                        file_type,
                        file_size,
                        mtime_ns,
                        backup_path,
                    ),
                )
                conn.commit()
                record_id = cursor.lastrowid
            self.prune()
            return record_id
        except (OSError, sqlite3.Error) as e:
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
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to read move history: {e}")
            return []

    def count(self) -> int:
        try:
            with closing(self._get_connection()) as conn:
                row = conn.execute("SELECT COUNT(*) FROM move_history").fetchone()
                return int(row[0]) if row else 0
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to count move history: {e}")
            return 0

    def undo(self, record_id: int, force: bool = False) -> tuple[bool, str]:
        try:
            with closing(self._get_connection()) as conn:
                row = conn.execute(
                    "SELECT * FROM move_history WHERE id = ?",
                    (record_id,),
                ).fetchone()
                if row is None:
                    return False, "Move not found."

                if row["status"] == "UNDONE":
                    return False, "This move has already been undone."
                if row["status"] not in {"MOVED", "MISSING", "CHANGED"}:
                    return False, "This move is unavailable."

                source = Path(row["source_path"])
                destination = Path(row["dest_path"])

                if not destination.is_file():
                    conn.execute(
                        "UPDATE move_history SET status = 'MISSING' WHERE id = ?",
                        (record_id,),
                    )
                    conn.commit()
                    return False, (
                        "The moved file no longer exists at its destination. "
                        "Reconnect the drive or restore the file, then retry."
                    )

                stored_size = row["file_size"]
                stored_mtime = row["mtime_ns"]
                if stored_size is not None and stored_mtime is not None:
                    current_size, current_mtime = self._file_signature(destination)
                    if (
                        current_size != stored_size
                        or current_mtime != stored_mtime
                    ):
                        conn.execute(
                            "UPDATE move_history SET status = 'CHANGED' WHERE id = ?",
                            (record_id,),
                        )
                        conn.commit()
                        if not force:
                            return False, (
                                "The destination file has changed since it was "
                                "moved. Undo cancelled to avoid restoring the "
                                "wrong file. Retry with 'Restore Anyway' if you "
                                "are sure."
                            )

                if source.exists():
                    return False, "A file already exists at the original location."

                if not source.parent.exists():
                    return False, "The original folder no longer exists."

                try:
                    move_no_overwrite(destination, source)
                except FileExistsError:
                    return False, "A file already exists at the original location."
                except OSError as e:
                    logger.error(f"Failed to move file during undo: {e}")
                    return False, f"Could not undo the move: {e}"

                self._add_exclusion(conn, source)

                backup_note = ""
                backup_value = row["backup_path"]
                if backup_value:
                    backup = Path(backup_value)
                    if backup.is_file() and not destination.exists():
                        try:
                            os.rename(backup, destination)
                            backup_note = " The previous destination file was restored."
                        except OSError as e:
                            logger.warning(
                                f"Could not restore overwrite backup "
                                f"'{backup}': {e}"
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

                conn.execute(
                    """
                    UPDATE move_history
                    SET status = 'UNDONE', undone_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (record_id,),
                )
                conn.commit()
                return True, (
                    f"Restored '{source.name}' to its original folder."
                    f"{backup_note}"
                )
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to undo move {record_id}: {e}")
            return False, f"Could not undo the move: {e}"

    def prune(self) -> None:
        try:
            with closing(self._get_connection()) as conn:
                rows = conn.execute(
                    """
                    SELECT backup_path FROM move_history
                    WHERE id NOT IN (
                        SELECT id FROM move_history ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (self.max_rows,),
                ).fetchall()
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

            for row in rows:
                backup = row["backup_path"]
                if not backup:
                    continue
                try:
                    if os.path.isfile(backup):
                        os.remove(backup)
                except OSError as e:
                    logger.warning(
                        f"Could not remove pruned history backup '{backup}': {e}"
                    )
        except (OSError, sqlite3.Error) as e:
            logger.error(f"Failed to prune move history: {e}")
