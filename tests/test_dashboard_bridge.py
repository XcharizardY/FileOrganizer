import sqlite3

from fileorganizer.dashboard_bridge import DashboardBridge
from fileorganizer.history import MoveHistory


def _create_dashboard_db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY,
            name TEXT
        );
        CREATE TABLE projects (
            id INTEGER PRIMARY KEY,
            name TEXT,
            client_id INTEGER,
            status TEXT
        );
        INSERT INTO clients (id, name) VALUES (1, 'Bob');
        INSERT INTO projects (id, name, client_id, status) VALUES
            (1, 'Acme', 1, 'Active'),
            (2, 'Finished', 1, 'Completed'),
            (3, 'Orphan', NULL, 'Active');
    """)
    conn.commit()
    conn.close()


def _table_exists(path, name):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone() is not None
    finally:
        conn.close()


def test_dashboard_log_failure_is_durably_queued_and_retried(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    history = MoveHistory(str(tmp_path / "history.db"))
    record_id = history.record_move(
        "C:/Downloads/invoice.pdf",
        "C:/Docs/invoice.pdf",
        "Documents",
        ".pdf",
    )
    assert record_id is not None
    assert history.queue_dashboard_log(
        record_id,
        1,
        1,
        "Acme invoice.pdf",
        "C:/Docs/Acme invoice.pdf",
        "INVOICE",
        ".pdf",
    )
    assert len(history.pending_dashboard_logs()) == 1

    dashboard = DashboardBridge(str(db_path))
    row_id = dashboard.log_document(
        project_id=1,
        client_id=1,
        file_name="Acme invoice.pdf",
        dest_path="C:/Docs/Acme invoice.pdf",
        category="INVOICE",
        file_type=".pdf",
    )
    assert row_id is not None
    assert history.complete_dashboard_log(record_id, row_id)

    assert history.pending_dashboard_logs() == []
    assert history.get(record_id)["dashboard_pending"] == 0
    assert history.get(record_id)["dashboard_row_id"] == row_id


def test_ensure_schema_and_get_active_projects(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)

    bridge = DashboardBridge(str(db_path))

    assert _table_exists(db_path, "project_documents")
    projects = bridge.get_active_projects()
    assert {project["project_name"] for project in projects} == {"Acme", "Orphan"}
    acme = next(project for project in projects if project["project_name"] == "Acme")
    assert acme["client_name"] == "Bob"


def test_log_document_inserts_new_row(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    bridge = DashboardBridge(str(db_path))

    bridge.log_document(
        project_id=1,
        client_id=1,
        file_name="Acme invoice.pdf",
        dest_path="C:/Docs/Acme invoice.pdf",
        category="INVOICE",
        file_type=".pdf",
    )

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("""
            SELECT project_id, client_id, file_name, file_path, file_type, category, status
            FROM project_documents
        """).fetchone()
    finally:
        conn.close()

    assert row == (
        1,
        1,
        "Acme invoice.pdf",
        "C:/Docs/Acme invoice.pdf",
        ".pdf",
        "INVOICE",
        "NEW",
    )


def test_unrelated_database_is_rejected_without_schema_changes(tmp_path):
    db_path = tmp_path / "unrelated.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE personal_notes (id INTEGER PRIMARY KEY, body TEXT)")
        connection.execute("INSERT INTO personal_notes (body) VALUES ('keep intact')")

    error = DashboardBridge.validate_database(str(db_path))

    assert error is not None
    assert "not a compatible" in error
    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        note = connection.execute("SELECT body FROM personal_notes").fetchone()
    assert tables == {"personal_notes"}
    assert note == ("keep intact",)


def test_bridge_does_not_mutate_an_unrelated_database(tmp_path):
    db_path = tmp_path / "unrelated.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE personal_notes (body TEXT)")

    try:
        DashboardBridge(str(db_path))
    except ValueError as error:
        assert "not a compatible" in str(error)
    else:
        raise AssertionError("Expected an incompatible database to be rejected")

    assert not _table_exists(db_path, "project_documents")


def test_missing_database_file_is_not_created(tmp_path):
    db_path = tmp_path / "typo.db"

    try:
        DashboardBridge(str(db_path))
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("Expected a missing dashboard database to be rejected")

    assert not db_path.exists()


def test_null_project_status_is_treated_as_active(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO projects (id, name, client_id, status) VALUES (4, 'Nullable', 1, NULL)")
    conn.commit()
    conn.close()

    bridge = DashboardBridge(str(db_path))

    assert "Nullable" in {
        project["project_name"] for project in bridge.get_active_projects()
    }


def test_mark_restored_updates_matching_document_row(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    bridge = DashboardBridge(str(db_path))

    bridge.log_document(
        project_id=1,
        client_id=1,
        file_name="Acme invoice.pdf",
        dest_path="C:/Docs/Acme invoice.pdf",
        category="INVOICE",
        file_type=".pdf",
    )
    bridge.mark_restored("C:/Docs/Acme invoice.pdf", "C:/Downloads/Acme invoice.pdf")

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT file_path, status FROM project_documents"
        ).fetchone()
    finally:
        conn.close()

    assert row == ("C:/Downloads/Acme invoice.pdf", "RESTORED")


def test_mark_restored_uses_the_history_row_id_not_just_the_path(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    bridge = DashboardBridge(str(db_path))
    first_row = bridge.log_document(
        project_id=1,
        client_id=1,
        file_name="first.pdf",
        dest_path="C:/Docs/shared.pdf",
        category="GENERAL",
        file_type=".pdf",
    )
    bridge.log_document(
        project_id=1,
        client_id=1,
        file_name="second.pdf",
        dest_path="C:/Docs/shared.pdf",
        category="GENERAL",
        file_type=".pdf",
    )
    assert first_row is not None

    assert (
        bridge.mark_restored(
            "C:/Docs/shared.pdf",
            "C:/Downloads/first.pdf",
            row_id=first_row,
        )
        is True
    )

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, file_path, status FROM project_documents ORDER BY id"
        ).fetchall()
    finally:
        conn.close()

    assert rows[0] == (first_row, "C:/Downloads/first.pdf", "RESTORED")
    assert rows[1][1] == "C:/Docs/shared.pdf"
    assert rows[1][2] == "NEW"


def test_mark_restored_does_not_fall_back_when_the_row_id_is_missing(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    bridge = DashboardBridge(str(db_path))
    bridge.log_document(
        project_id=1,
        client_id=1,
        file_name="first.pdf",
        dest_path="C:/Docs/shared.pdf",
        category="GENERAL",
        file_type=".pdf",
    )

    restored = bridge.mark_restored(
        "C:/Docs/shared.pdf",
        "C:/Downloads/first.pdf",
        row_id=9999,
    )

    assert restored is False
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT file_path, status FROM project_documents"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("C:/Docs/shared.pdf", "NEW")


def test_log_document_marks_constraint_failures_as_permanent(tmp_path):
    db_path = tmp_path / "freelance.db"
    _create_dashboard_db(db_path)
    bridge = DashboardBridge(str(db_path))

    row_id = bridge.log_document(
        project_id=9999,
        client_id=1,
        file_name="orphan.pdf",
        dest_path="C:/Docs/orphan.pdf",
        category="GENERAL",
        file_type=".pdf",
    )

    assert row_id is None
    assert bridge.last_error_permanent is True
    assert bridge.last_error
