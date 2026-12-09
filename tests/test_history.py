import sqlite3

from fileorganizer.history import MoveHistory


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


def test_undo_restores_overwrite_backup(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    backup = docs / "report (1).pdf"
    destination.write_text("new", encoding="utf-8")
    backup.write_text("old", encoding="utf-8")
    record_id = history.record_move(
        str(source), str(destination), "Documents", ".pdf", backup_path=str(backup)
    )

    success, message, _status = history.undo(record_id)

    assert success is True
    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"
    assert "previous destination file was restored" in message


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

    assert {"file_size", "mtime_ns", "backup_path"} <= columns
    assert "sort_exclusions" in tables


def test_pruning_removes_the_pruned_overwrite_backup(tmp_path):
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
