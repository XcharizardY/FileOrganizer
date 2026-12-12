import os
import sqlite3
import threading
import time

from fileorganizer.history import (
    MAX_DASHBOARD_RETRY_ATTEMPTS,
    MoveHistory,
)
from fileorganizer.safe_move import move_no_overwrite


def _make_history(tmp_path, max_rows=1000):
    return MoveHistory(str(tmp_path / "history.db"), max_rows=max_rows)


def test_record_move_and_recent_order(tmp_path):
    history = _make_history(tmp_path)

    first = history.record_move("C:/Downloads/a.pdf", "C:/Docs/a.pdf", "Documents", ".pdf")
    second = history.record_move("C:/Downloads/b.pdf", "C:/Docs/b.pdf", "Documents", ".pdf")

    records = history.recent()

    assert [record["id"] for record in records] == [second, first]
    assert records[0]["file_name"] == "b.pdf"
    assert records[0]["status"] == "MOVED"
    assert records[0]["base_category"] == "Documents"
    assert records[0]["file_type"] == ".pdf"


def test_undo_restores_file_to_original_folder(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message, _status = history.undo(record_id)

    assert success is True
    assert "Restored" in message
    assert source.read_text(encoding="utf-8") == "demo"
    assert not destination.exists()
    assert history.recent()[0]["status"] == "UNDONE"


def test_record_move_stores_destination_signature(tmp_path):
    history = _make_history(tmp_path)
    docs = tmp_path / "Docs"
    docs.mkdir()
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")

    history.record_move("C:/Downloads/report.pdf", str(destination), "Documents", ".pdf")

    record = history.recent()[0]
    assert record["file_size"] == len("demo")
    assert record["mtime_ns"] == destination.stat().st_mtime_ns


def test_undo_refuses_when_destination_changed(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")
    destination.write_text("a completely different file", encoding="utf-8")

    success, message, _status = history.undo(record_id)

    assert success is False
    assert "changed" in message
    assert destination.is_file()
    assert not source.exists()
    assert history.recent()[0]["status"] == "CHANGED"


def test_legacy_rows_without_signature_can_be_undone(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    with sqlite3.connect(history.db_path) as conn:
        conn.execute(
            "UPDATE move_history SET file_size = NULL, mtime_ns = NULL WHERE id = ?",
            (record_id,),
        )

    success, _message, _status = history.undo(record_id)

    assert success is True
    assert source.is_file()


def test_schema_migration_adds_signature_columns(tmp_path):
    db_path = tmp_path / "old-history.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE move_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                moved_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                source_path TEXT NOT NULL,
                dest_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                base_category TEXT,
                file_type TEXT,
                status TEXT NOT NULL DEFAULT 'MOVED',
                undone_at DATETIME
            )
            """
        )

    MoveHistory(str(db_path))

    with sqlite3.connect(db_path) as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(move_history)")
        }

    assert {"file_size", "mtime_ns"} <= columns


def test_undo_refuses_when_destination_is_missing(tmp_path):
    history = _make_history(tmp_path)
    source = tmp_path / "Downloads" / "report.pdf"
    source.parent.mkdir()
    destination = tmp_path / "Docs" / "report.pdf"
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message, _status = history.undo(record_id)

    assert success is False
    assert "no longer exists" in message
    assert history.recent()[0]["status"] == "MISSING"


def test_undo_refuses_when_original_path_is_occupied(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    source.write_text("new", encoding="utf-8")
    destination = docs / "report.pdf"
    destination.write_text("old", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message, _status = history.undo(record_id)

    assert success is False
    assert "already exists" in message
    assert destination.is_file()


def test_undo_refuses_when_original_folder_is_missing(tmp_path):
    history = _make_history(tmp_path)
    source = tmp_path / "Gone" / "report.pdf"
    docs = tmp_path / "Docs"
    docs.mkdir()
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message, _status = history.undo(record_id)

    assert success is False
    assert "folder no longer exists" in message
    assert destination.is_file()


def test_undo_twice_is_refused(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    assert history.undo(record_id)[0] is True
    success, message, _status = history.undo(record_id)

    assert success is False
    assert "already been undone" in message


def test_history_is_pruned_to_max_rows(tmp_path):
    history = _make_history(tmp_path, max_rows=2)

    ids = [
        history.record_move(f"C:/Downloads/{name}.pdf", f"C:/Docs/{name}.pdf")
        for name in ("a", "b", "c")
    ]

    records = history.recent()

    assert len(records) == 2
    assert {record["id"] for record in records} == set(ids[1:])


def test_unknown_undo_record_is_refused(tmp_path):
    history = _make_history(tmp_path)

    success, message, _status = history.undo(9999)

    assert success is False
    assert "not found" in message

def test_undo_records_a_persistent_sort_exclusion(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    assert history.undo(record_id)[0] is True
    assert history.is_excluded(source) is True

    source.write_text("a new version", encoding="utf-8")

    assert history.is_excluded(source) is False


def test_undo_exclusion_survives_a_new_history_instance(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")
    assert history.undo(record_id)[0] is True
    history.close()

    reopened = MoveHistory(history.db_path)

    assert reopened.is_excluded(source) is True
    reopened.close()


def test_undo_with_force_restores_changed_destination(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")
    destination.write_text("changed at the destination", encoding="utf-8")

    assert history.undo(record_id)[0] is False
    assert history.recent()[0]["status"] == "CHANGED"

    success, message, _status = history.undo(record_id, force=True)

    assert success is True
    assert source.read_text(encoding="utf-8") == "changed at the destination"
    assert "Restored" in message


def test_pending_overwrite_with_missing_destination_recovers_backup(tmp_path):
    from fileorganizer.safe_move import move_no_overwrite

    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = docs / "report (1).pdf"
    source.write_text("incoming", encoding="utf-8")
    destination.write_text("original", encoding="utf-8")
    record_id = history.begin_move(
        str(source), str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.record_backup(record_id, str(backup), str(destination))
    move_no_overwrite(destination, backup)

    assert history.cancel_move(record_id) is True
    assert history.get(record_id)["status"] == "PENDING"

    result = history.undo(record_id)

    assert result.success is True
    assert source.read_text(encoding="utf-8") == "incoming"
    assert destination.read_text(encoding="utf-8") == "original"
    assert not backup.exists()
    assert history.get(record_id)["status"] == "UNDONE"
    assert history.is_excluded(source) is True


def test_pending_overwrite_does_not_restore_changed_backup(tmp_path):
    from fileorganizer.safe_move import move_no_overwrite

    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = docs / "report (1).pdf"
    source.write_text("incoming", encoding="utf-8")
    destination.write_text("original", encoding="utf-8")
    record_id = history.begin_move(
        str(source), str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.record_backup(record_id, str(backup), str(destination))
    move_no_overwrite(destination, backup)
    backup.write_text("backup changed after interrupted move", encoding="utf-8")

    result = history.undo(record_id)

    assert result.success is False
    assert result.status == "BACKUP_CHANGED"
    assert backup.read_text(encoding="utf-8") == "backup changed after interrupted move"
    assert source.read_text(encoding="utf-8") == "incoming"
    assert history.get(record_id)["status"] == "PENDING"


def test_undo_clears_a_pending_move_that_never_started(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    source = downloads / "report.pdf"
    source.write_text("incoming", encoding="utf-8")
    destination = tmp_path / "Docs" / "report.pdf"

    record_id = history.begin_move(
        str(source), str(destination), "Documents", ".pdf"
    )
    assert record_id is not None

    result = history.undo(record_id)

    assert result.success is True
    assert result.status == "CANCELLED"
    assert history.get(record_id) is None
    assert source.read_text(encoding="utf-8") == "incoming"
    assert not destination.exists()


def test_undo_does_not_restore_unverified_legacy_backup(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = tmp_path / "AppData" / "backups" / "replacement.pdf"
    destination.write_text("new", encoding="utf-8")
    backup.parent.mkdir(parents=True)
    backup.write_text("unverified replacement", encoding="utf-8")
    record_id = history.record_move(
        str(source), str(destination), "Documents", ".pdf", backup_path=str(backup)
    )
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE move_history SET backup_size = NULL, backup_mtime_ns = NULL WHERE id = ?",
            (record_id,),
        )

    result = history.undo(record_id)

    assert result.success is True
    assert source.read_text(encoding="utf-8") == "new"
    assert backup.read_text(encoding="utf-8") == "unverified replacement"
    assert not destination.exists()


def test_undo_rejects_backup_replacement_with_same_size_and_mtime(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = docs / ".fileorganizer-backups" / "replacement.pdf"
    source.write_text("incoming", encoding="utf-8")
    destination.write_text("old-content", encoding="utf-8")
    backup.parent.mkdir()
    record_id = history.begin_move(str(source), str(destination), "Documents", ".pdf")
    assert record_id is not None
    assert history.record_backup(record_id, str(backup), str(destination))
    move_no_overwrite(destination, backup)
    saved_mtime = backup.stat().st_mtime_ns
    backup.write_text("new-content", encoding="utf-8")
    os.utime(backup, ns=(saved_mtime, saved_mtime))

    result = history.undo(record_id)

    assert result.success is False
    assert result.status == "BACKUP_CHANGED"
    assert backup.read_text(encoding="utf-8") == "new-content"
    assert source.read_text(encoding="utf-8") == "incoming"


def test_undo_restores_verified_overwrite_backup(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = tmp_path / "AppData" / "backups" / "report.pdf"
    source.write_text("new", encoding="utf-8")
    destination.write_text("old", encoding="utf-8")
    backup.parent.mkdir(parents=True)
    record_id = history.begin_move(str(source), str(destination), "Documents", ".pdf")
    assert record_id is not None
    assert history.record_backup(record_id, str(backup), str(destination))
    move_no_overwrite(destination, backup)
    move_no_overwrite(source, destination)
    assert history.complete_move(record_id, str(destination), str(backup))

    result = history.undo(record_id)

    assert result.success is True
    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"
    assert not backup.exists()


def test_missing_destination_can_be_retried(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")
    mtime_ns = destination.stat().st_mtime_ns
    destination.unlink()

    success, message, _status = history.undo(record_id)
    assert success is False
    assert "no longer exists" in message
    assert history.recent()[0]["status"] == "MISSING"

    destination.write_text("demo", encoding="utf-8")
    import os
    os.utime(destination, ns=(mtime_ns, mtime_ns))

    assert history.undo(record_id)[0] is True
    assert source.is_file()


def test_schema_migration_adds_backup_column_and_exclusions(tmp_path):
    db_path = tmp_path / "old-history.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE move_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                moved_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                source_path TEXT NOT NULL,
                dest_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                base_category TEXT,
                file_type TEXT,
                status TEXT NOT NULL DEFAULT 'MOVED',
                undone_at DATETIME
            )
            """
        )

    MoveHistory(str(db_path))

    with sqlite3.connect(db_path) as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(move_history)")
        }
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert {
        "file_size",
        "mtime_ns",
        "backup_path",
        "backup_sha256",
        "backup_created_at",
    } <= columns
    assert "sort_exclusions" in tables


def test_schema_migration_seeds_backup_creation_time_from_move_time(tmp_path):
    db_path = tmp_path / "old-history.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE move_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                moved_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                source_path TEXT NOT NULL,
                dest_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'MOVED',
                backup_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO move_history
                (moved_at, source_path, dest_path, file_name, status,
                 backup_path)
            VALUES
                ('2020-01-01 00:00:00', 'C:/Downloads/a.pdf',
                 'C:/Docs/a.pdf', 'a.pdf', 'PENDING', 'C:/Backups/a.pdf')
            """
        )

    MoveHistory(str(db_path))

    with sqlite3.connect(db_path) as conn:
        created_at = conn.execute(
            "SELECT backup_created_at FROM move_history"
        ).fetchone()[0]

    assert created_at == 1577836800.0  # 2020-01-01 00:00:00 UTC


def test_pruning_removes_expired_overwrite_backup_with_history_row(tmp_path):
    history = _make_history(tmp_path, max_rows=1)
    docs = tmp_path / "Docs"
    docs.mkdir()
    backup = docs / "report (1).pdf"
    backup.write_text("old", encoding="utf-8")

    history.record_move(
        str(tmp_path / "Downloads" / "report.pdf"),
        str(docs / "report.pdf"),
        "Documents",
        ".pdf",
        backup_path=str(backup),
    )
    history.record_move(
        str(tmp_path / "Downloads" / "newer.pdf"),
        str(docs / "newer.pdf"),
        "Documents",
        ".pdf",
    )

    # Expired rows and their backups are pruned together so a backup can
    # never stay on disk without a visible history entry.
    assert not backup.exists()
    assert len(history.recent()) == 1


def test_dashboard_row_id_is_stored_and_returned(tmp_path):
    history = _make_history(tmp_path)
    record_id = history.record_move(
        "C:/Downloads/a.pdf", "C:/Docs/a.pdf", "Documents", ".pdf"
    )

    assert record_id is not None
    assert history.set_dashboard_row(record_id, 42) is True

    record = history.get(record_id)
    assert record is not None
    assert record["dashboard_row_id"] == 42


def test_undo_discards_a_queued_dashboard_insert(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(
        str(source), str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.queue_dashboard_log(
        record_id, 1, 1, "report.pdf", str(destination), "GENERAL", ".pdf"
    )

    result = history.undo(record_id)

    assert result.success is True
    assert history.pending_dashboard_logs() == []
    assert history.get(record_id)["dashboard_pending"] == 0


def test_permanent_dashboard_failure_is_dropped_and_queue_continues(tmp_path):
    history = _make_history(tmp_path)
    first = history.record_move(
        "C:/Downloads/first.pdf", "C:/Docs/first.pdf", "Documents", ".pdf"
    )
    second = history.record_move(
        "C:/Downloads/second.pdf", "C:/Docs/second.pdf", "Documents", ".pdf"
    )
    for record_id, name in ((first, "first.pdf"), (second, "second.pdf")):
        assert record_id is not None
        assert history.queue_dashboard_log(
            record_id, 1, 1, name, f"C:/Docs/{name}", "GENERAL", ".pdf"
        )

    assert (
        history.fail_dashboard_log(
            int(first), "project row was deleted", permanent=True
        ).dropped
        is True
    )

    pending = history.pending_dashboard_logs()
    assert [item["history_id"] for item in pending] == [second]
    assert history.get(int(first))["dashboard_pending"] == 0
    assert history.get(int(first))["dashboard_lost"] == 1


def test_transient_dashboard_failure_stays_queued_until_the_long_limit(tmp_path):
    history = _make_history(tmp_path)
    record_id = history.record_move(
        "C:/Downloads/report.pdf", "C:/Docs/report.pdf", "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.queue_dashboard_log(
        record_id, 1, 1, "report.pdf", "C:/Docs/report.pdf", "GENERAL", ".pdf"
    )

    for attempt in range(50):
        result = history.fail_dashboard_log(
            record_id, f"database locked (attempt {attempt})"
        )
        assert result.queued is True
        assert result.dropped is False

    pending = history.pending_dashboard_logs()
    assert [item["history_id"] for item in pending] == [record_id]
    assert pending[0]["attempts"] == 50
    assert history.get(record_id)["dashboard_pending"] == 1


def test_dashboard_retry_limit_drops_the_row_and_records_the_loss(tmp_path):
    history = _make_history(tmp_path)
    record_id = history.record_move(
        "C:/Downloads/report.pdf", "C:/Docs/report.pdf", "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.queue_dashboard_log(
        record_id, 1, 1, "report.pdf", "C:/Docs/report.pdf", "GENERAL", ".pdf"
    )
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE dashboard_retry SET attempts = ? WHERE history_id = ?",
            (MAX_DASHBOARD_RETRY_ATTEMPTS - 1, record_id),
        )
        connection.commit()

    result = history.fail_dashboard_log(record_id, "dashboard stayed offline")

    assert result.queued is False
    assert result.dropped is True
    assert result.attempts == MAX_DASHBOARD_RETRY_ATTEMPTS
    assert history.pending_dashboard_logs() == []
    record = history.get(record_id)
    assert record["dashboard_pending"] == 0
    assert record["dashboard_lost"] == 1
    assert history.dashboard_lost_count() == 1


def test_last_error_is_thread_local(tmp_path):
    history = _make_history(tmp_path)
    history.last_error = "main thread failure"
    seen = []

    def read_in_worker():
        seen.append(history.last_error)
        history.last_error = "worker thread failure"

    thread = threading.Thread(target=read_in_worker)
    thread.start()
    thread.join()

    assert seen == [""]
    assert history.last_error == "main thread failure"


def test_close_thread_connection_releases_only_this_threads_connection(tmp_path):
    history = _make_history(tmp_path)
    history.recent()
    assert len(history._connections) == 1

    history.close_thread_connection()

    assert len(history._connections) == 0
    assert history.recent() == []


def test_pruning_keeps_rows_with_queued_dashboard_inserts(tmp_path):
    history = _make_history(tmp_path, max_rows=1)
    first = history.record_move(
        "C:/Downloads/first.pdf", "C:/Docs/first.pdf", "Documents", ".pdf"
    )
    assert first is not None
    assert history.queue_dashboard_log(
        first, 1, 1, "first.pdf", "C:/Docs/first.pdf", "GENERAL", ".pdf"
    )
    second = history.record_move(
        "C:/Downloads/second.pdf", "C:/Docs/second.pdf", "Documents", ".pdf"
    )

    # The first row is outside the normal window, but dropping it would make
    # the queued dashboard insert impossible to complete later.
    assert {record["id"] for record in history.recent()} == {first, second}
    assert [item["history_id"] for item in history.pending_dashboard_logs()] == [
        first
    ]


def test_recent_can_load_retained_rows_beyond_the_normal_history_limit(tmp_path):
    history = _make_history(tmp_path)
    with sqlite3.connect(history.db_path) as connection:
        connection.executemany(
            "INSERT INTO move_history (source_path, dest_path, file_name) "
            "VALUES (?, ?, ?)",
            [
                (f"C:/Downloads/{index}.pdf", f"C:/Docs/{index}.pdf", f"{index}.pdf")
                for index in range(1005)
            ],
        )
        connection.commit()

    # Retained rows with modified backups can push the table past the normal
    # 1,000-row window; the dialog must still be able to page to all of them.
    assert len(history.recent(1005)) == 1005


def test_record_backup_stores_its_creation_time(tmp_path):
    history = _make_history(tmp_path)
    destination = tmp_path / "Docs" / "report.pdf"
    destination.parent.mkdir()
    destination.write_text("original", encoding="utf-8")
    backup = tmp_path / "backups" / "report (1).pdf"
    backup.parent.mkdir()

    record_id = history.begin_move(
        "C:/Downloads/report.pdf", str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    before = time.time()
    assert history.record_backup(int(record_id), str(backup), str(destination))
    after = time.time()

    record = history.get(int(record_id))
    assert record is not None
    assert before <= float(record["backup_created_at"]) <= after


def _interrupted_overwrite_backup(tmp_path):
    history = _make_history(tmp_path)
    root = tmp_path / "backups"
    destination = tmp_path / "Docs" / "report.pdf"
    destination.parent.mkdir(parents=True)
    destination.write_text("previous destination", encoding="utf-8")
    backup = root / "key" / "report (1).pdf"
    backup.parent.mkdir(parents=True)
    record_id = history.begin_move(
        "C:/Downloads/report.pdf", str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.record_backup(int(record_id), str(backup), str(destination))
    move_no_overwrite(destination, backup)
    return history, root, backup, int(record_id)


def test_cleanup_removes_expired_interrupted_overwrite_backup(tmp_path):
    history, root, backup, record_id = _interrupted_overwrite_backup(tmp_path)
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE move_history SET backup_created_at = ? WHERE id = ?",
            (time.time() - 120, record_id),
        )
        connection.commit()

    assert (
        history.cleanup_orphan_backups(max_age_seconds=60, roots=[root]) == 1
    )

    assert not backup.exists()
    record = history.get(record_id)
    assert record is not None
    assert record["status"] == "PENDING"
    assert record["backup_path"] is None
    assert record["backup_created_at"] is None


def test_cleanup_keeps_recent_interrupted_overwrite_backup(tmp_path):
    history, root, backup, _record_id = _interrupted_overwrite_backup(tmp_path)

    assert history.cleanup_orphan_backups(max_age_seconds=3600, roots=[root]) == 0

    assert backup.is_file()


def test_cleanup_keeps_modified_interrupted_overwrite_backup(tmp_path):
    history, root, backup, record_id = _interrupted_overwrite_backup(tmp_path)
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE move_history SET backup_created_at = ? WHERE id = ?",
            (time.time() - 120, record_id),
        )
        connection.commit()
    backup.write_text("changed after the backup", encoding="utf-8")

    assert (
        history.cleanup_orphan_backups(max_age_seconds=60, roots=[root]) == 0
    )

    assert backup.read_text(encoding="utf-8") == "changed after the backup"


def test_interrupted_backup_without_timestamp_uses_first_seen_tracking(tmp_path):
    history, root, backup, record_id = _interrupted_overwrite_backup(tmp_path)
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE move_history SET backup_created_at = NULL WHERE id = ?",
            (record_id,),
        )
        connection.commit()

    assert (
        history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 0
    )
    assert backup.is_file()

    assert (
        history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 1
    )
    assert not backup.exists()
    record = history.get(record_id)
    assert record is not None
    assert record["backup_path"] is None


def test_orphan_backup_cleanup_removes_only_unreferenced_files(tmp_path):
    history = _make_history(tmp_path)
    root = tmp_path / "backups"
    referenced = root / "keep" / "old.pdf"
    orphan = root / "orphan" / "leftover.pdf"
    referenced.parent.mkdir(parents=True)
    orphan.parent.mkdir(parents=True)
    referenced.write_text("keep", encoding="utf-8")
    orphan.write_text("remove", encoding="utf-8")
    os.utime(orphan, (0, 0))
    history.record_move(
        "C:/Downloads/a.pdf",
        "C:/Docs/a.pdf",
        "Documents",
        ".pdf",
        backup_path=str(referenced),
    )

    # The original file may be years old, but the orphan itself has only just
    # been observed. It must survive the first pass regardless of its mtime.
    assert (
        history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 0
    )
    assert orphan.is_file()
    assert (
        history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 1
    )
    assert referenced.is_file()
    assert not orphan.exists()


def test_changing_an_orphaned_backup_restarts_its_retention(tmp_path):
    history = _make_history(tmp_path)
    root = tmp_path / "backups"
    orphan = root / "orphan" / "leftover.pdf"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("first version", encoding="utf-8")

    assert history.cleanup_orphan_backups(roots=[root]) == 0
    orphan.write_text("changed after tracking", encoding="utf-8")

    # Even with an already-expired retention window, a changed orphan is kept
    # and its clock is restarted instead of being deleted on this pass.
    assert (
        history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 0
    )
    assert orphan.read_text(encoding="utf-8") == "changed after tracking"


def test_orphan_that_could_not_be_hashed_is_not_deleted(tmp_path, monkeypatch):
    history = _make_history(tmp_path)
    root = tmp_path / "backups"
    orphan = root / "orphan" / "leftover.pdf"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("unreadable during first pass", encoding="utf-8")
    real_fingerprint = MoveHistory._file_fingerprint
    calls = []

    def flaky_fingerprint(path):
        calls.append(path)
        if len(calls) == 1:
            return None
        return real_fingerprint(path)

    monkeypatch.setattr(
        MoveHistory, "_file_fingerprint", staticmethod(flaky_fingerprint)
    )

    # The first pass cannot hash the file, so it must not start the removal
    # clock as if the file had been verified.
    assert history.cleanup_orphan_backups(roots=[root]) == 0
    assert history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 0
    assert orphan.is_file()

    # Once a verified, unchanged fingerprint exists, the expired orphan can
    # finally be removed.
    assert history.cleanup_orphan_backups(max_age_seconds=-1, roots=[root]) == 1
    assert not orphan.exists()


def test_pruning_keeps_a_modified_backup_and_its_history_row(tmp_path):
    history = _make_history(tmp_path, max_rows=1)
    docs = tmp_path / "Docs"
    docs.mkdir()
    backup = docs / "report (1).pdf"
    backup.write_text("original", encoding="utf-8")

    first = history.record_move(
        str(tmp_path / "Downloads" / "report.pdf"),
        str(docs / "report.pdf"),
        "Documents",
        ".pdf",
        backup_path=str(backup),
    )
    backup.write_text("changed after backup", encoding="utf-8")
    second = history.record_move(
        str(tmp_path / "Downloads" / "newer.pdf"),
        str(docs / "newer.pdf"),
        "Documents",
        ".pdf",
    )

    # The modified backup is not safe to delete, so its row stays visible
    # instead of becoming an untraceable orphan file.
    records = history.recent()
    assert {record["id"] for record in records} == {first, second}
    assert backup.read_text(encoding="utf-8") == "changed after backup"


def test_backup_fingerprint_detects_changed_middle_with_same_metadata(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = docs / "report (1).pdf"
    source.write_text("incoming", encoding="utf-8")
    original = "old-" + "x" * (600 * 1024) + "-end"
    destination.write_text(original, encoding="utf-8")
    record_id = history.begin_move(
        str(source), str(destination), "Documents", ".pdf"
    )
    assert record_id is not None
    assert history.record_backup(record_id, str(backup), str(destination))
    move_no_overwrite(destination, backup)
    saved_mtime = backup.stat().st_mtime_ns
    # Replace one byte in the middle without changing the file length, then
    # put the original modified time back. Only the full-file hash can detect
    # this edit; a size/mtime check or a first/last-chunk hash cannot.
    assert len(original) == 4 + 600 * 1024 + 4
    modified = (
        "old-"
        + "x" * (200 * 1024)
        + "y"
        + "x" * (400 * 1024 - 1)
        + "-end"
    )
    assert len(modified) == len(original)
    backup.write_text(modified, encoding="utf-8")
    os.utime(backup, ns=(saved_mtime, saved_mtime))

    result = history.undo(record_id)

    assert result.success is False
    assert result.status == "BACKUP_CHANGED"
    assert "y" in backup.read_text(encoding="utf-8")
