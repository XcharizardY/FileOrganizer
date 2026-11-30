import sqlite3

from dashboard_bridge import DashboardBridge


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


def test_missing_projects_table_is_handled_gracefully(tmp_path):
    db_path = tmp_path / "empty.db"
    bridge = DashboardBridge(str(db_path))

    assert bridge.get_active_projects() == []
    assert _table_exists(db_path, "project_documents")
