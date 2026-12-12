import sqlite3
from dataclasses import replace
from pathlib import Path

import fileorganizer.ai_sorter as ai_sorter
from fileorganizer.background_watcher import BackgroundWatcher
from fileorganizer.config_store import AppConfig
from fileorganizer.history import MAX_DASHBOARD_RETRY_ATTEMPTS, MoveHistory


def _config(tmp_path, routing_map=None):
    downloads = tmp_path / "Downloads"
    downloads.mkdir(exist_ok=True)
    return AppConfig(
        watch_folders=[str(downloads)],
        use_chronological=False,
        routing_map=routing_map or {"Documents": str(tmp_path / "Docs")},
        sort_by_extension=False,
        duplicate_policy="rename",
        ignore_patterns=[],
        ignore_hidden=True,
        min_file_age_seconds=0,
    )


def test_scan_once_moves_file_and_records_history(tmp_path):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("demo", encoding="utf-8")

    history = MoveHistory(str(tmp_path / "history.db"))
    batches = []
    statuses = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_files_organized=batches.append,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    moved = watcher.scan_once()

    destination = docs / "report.pdf"
    assert destination.is_file()
    assert not source.exists()
    assert [item["filename"] for item in moved] == ["report.pdf"]
    assert [item["filename"] for item in batches[0]] == ["report.pdf"]
    records = history.recent()
    assert len(records) == 1
    assert records[0]["source_path"] == str(source)
    assert records[0]["dest_path"] == str(destination)
    assert records[0]["file_name"] == "report.pdf"
    assert statuses == [(0, 0, "", "")]


def test_overwrite_backup_is_recorded_in_pending_history_before_move(
    tmp_path, monkeypatch
):
    config = replace(_config(tmp_path), duplicate_policy="overwrite")
    downloads = Path(config.watch_folders[0])
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    source.write_text("new", encoding="utf-8")
    destination.write_text("old", encoding="utf-8")
    history = MoveHistory(str(tmp_path / "history.db"))
    watcher = BackgroundWatcher(config, history=history)
    real_move = ai_sorter.move_no_overwrite
    observed = []

    def observe_move(src, dest):
        if Path(src) == destination:
            records = history.recent()
            observed.append(records[0]["backup_path"])
        return real_move(src, dest)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", observe_move)
    watcher.scan_once()

    assert len(observed) == 1
    assert observed[0] is not None
    assert Path(observed[0]).is_file()
    record = history.recent()[0]
    assert record["status"] == "MOVED"
    assert record["backup_path"] == observed[0]
    assert Path(record["backup_path"]).read_text(encoding="utf-8") == "old"
    assert destination.read_text(encoding="utf-8") == "new"


def test_failed_overwrite_backup_leaves_no_pending_history(
    tmp_path, monkeypatch
):
    config = replace(_config(tmp_path), duplicate_policy="overwrite")
    downloads = Path(config.watch_folders[0])
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    source.write_text("new", encoding="utf-8")
    destination.write_text("old", encoding="utf-8")
    history = MoveHistory(str(tmp_path / "history.db"))
    monkeypatch.setattr(history, "record_backup", lambda *args, **kwargs: False)
    watcher = BackgroundWatcher(config, history=history)

    assert watcher.scan_once() == []

    assert watcher.history_failed is True
    assert history.recent() == []
    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"


def test_scan_once_uses_custom_extension_map(tmp_path):
    config = replace(
        _config(tmp_path),
        extension_map={".psd": "Documents"},
    )
    downloads = Path(config.watch_folders[0])
    source = downloads / "mockup.psd"
    source.write_text("demo", encoding="utf-8")

    watcher = BackgroundWatcher(config)
    watcher.scan_once()

    assert (tmp_path / "Docs" / "mockup.psd").is_file()
    assert not source.exists()


def test_scan_once_skips_missing_watch_folders(tmp_path):
    config = AppConfig(watch_folders=[str(tmp_path / "Missing")], min_file_age_seconds=0)
    history = MoveHistory(str(tmp_path / "history.db"))
    watcher = BackgroundWatcher(config, history=history)

    watcher.scan_once()

    assert history.recent() == []


def test_failed_move_gets_backoff_and_manual_retry(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    for name in ("bad.pdf", "good.pdf"):
        (downloads / name).write_text("demo", encoding="utf-8")

    real_move = ai_sorter.move_no_overwrite
    attempts = []

    def flaky_move(source, destination):
        if Path(source).name == "bad.pdf":
            attempts.append("bad.pdf")
            raise OSError("file is locked")
        return real_move(source, destination)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", flaky_move)

    statuses = []
    watcher = BackgroundWatcher(
        config,
        history=MoveHistory(str(tmp_path / "history.db")),
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    moved = watcher.scan_once()
    assert [item["filename"] for item in moved] == ["good.pdf"]
    assert watcher.retry_tracker.pending_count() == 1
    assert "locked" in statuses[-1][2]
    assert attempts == ["bad.pdf"]

    # Backoff means the next poll cycle must not hammer the locked file.
    watcher.scan_once()
    assert attempts == ["bad.pdf"]

    # Scan Now clears cooldowns and tries again immediately.
    watcher.retry_now()
    watcher.scan_once()
    assert attempts == ["bad.pdf", "bad.pdf"]


def test_unsafe_routing_destination_is_ignored(tmp_path):
    bad_destination = tmp_path / "not-a-folder.txt"
    bad_destination.write_text("demo", encoding="utf-8")
    config = _config(
        tmp_path,
        routing_map={"Documents": str(bad_destination)},
    )
    downloads = Path(config.watch_folders[0])
    (downloads / "report.pdf").write_text("demo", encoding="utf-8")

    watcher = BackgroundWatcher(config)

    assert watcher.invalid_destinations
    watcher.scan_once()

    assert bad_destination.is_file()
    assert bad_destination.read_text(encoding="utf-8") == "demo"
    assert (downloads / "Documents" / "report.pdf").is_file()


def test_successful_retry_clears_waiting_state(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("demo", encoding="utf-8")

    real_move = ai_sorter.move_no_overwrite
    fail_once = {"value": True}

    def flaky_move(source_path, destination):
        if fail_once["value"]:
            fail_once["value"] = False
            raise OSError("file is locked")
        return real_move(source_path, destination)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", flaky_move)
    statuses = []
    watcher = BackgroundWatcher(
        config,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    assert watcher.scan_once() == []
    assert watcher.retry_tracker.pending_count() == 1

    watcher.retry_now()
    moved = watcher.scan_once()

    assert [item["filename"] for item in moved] == ["report.pdf"]
    assert (docs / "report.pdf").is_file()
    assert watcher.retry_tracker.pending_count() == 0
    assert statuses[-1] == (0, 0, "", "")


def test_stop_before_start_returns_immediately(tmp_path):
    import threading

    config = AppConfig(watch_folders=[str(tmp_path)], min_file_age_seconds=0)
    watcher = BackgroundWatcher(config)
    watcher.stop()

    thread = threading.Thread(target=watcher.start_watching, daemon=True)
    thread.start()
    thread.join(timeout=2)

    assert not thread.is_alive()

def test_undo_then_scan_does_not_move_restored_file_again(tmp_path):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("demo", encoding="utf-8")

    history = MoveHistory(str(tmp_path / "history.db"))
    watcher = BackgroundWatcher(config, history=history)

    watcher.scan_once()
    record = history.recent()[0]

    assert history.undo(record["id"])[0] is True
    assert source.is_file()

    assert watcher.scan_once() == []
    assert source.is_file()
    assert not (docs / "report.pdf").exists()


def test_history_write_failure_pauses_before_moves(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    for name in ("a.pdf", "b.pdf"):
        (downloads / name).write_text("demo", encoding="utf-8")

    history = MoveHistory(str(tmp_path / "history.db"))
    # A failed pre-move history write must abort before any file moves.
    monkeypatch.setattr(history, "begin_move", lambda **kwargs: None)
    statuses = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    moved_first = watcher.scan_once()
    assert moved_first == []
    assert watcher.history_failed is True
    assert "history" in statuses[-1][2].lower()

    moved_second = watcher.scan_once()
    assert moved_second == []
    assert len(list(downloads.glob("*.pdf"))) == 2


def test_history_row_is_pending_while_the_move_runs(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    (downloads / "report.pdf").write_text("demo", encoding="utf-8")
    history = MoveHistory(str(tmp_path / "history.db"))
    watcher = BackgroundWatcher(config, history=history)
    real_move = ai_sorter.move_no_overwrite
    observed = []

    def moving(source_path, destination_path):
        rows = history.recent()
        observed.append(
            (
                rows[0]["status"],
                Path(source_path).is_file(),
                Path(destination_path).exists(),
            )
        )
        return real_move(source_path, destination_path)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", moving)

    moved = watcher.scan_once()

    assert len(moved) == 1
    assert observed == [("PENDING", True, False)]
    assert history.recent()[0]["status"] == "MOVED"


def test_dashboard_bridge_reconnects_when_database_appears(tmp_path):
    import sqlite3

    config = replace(
        _config(tmp_path), dashboard_db_path=str(tmp_path / "freelance.db")
    )
    watcher = BackgroundWatcher(config)

    watcher._ensure_bridge()
    assert watcher.bridge is None

    db_path = tmp_path / "freelance.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE projects (
            id INTEGER PRIMARY KEY, name TEXT, client_id INTEGER, status TEXT
        );
        """
    )
    conn.commit()
    conn.close()
    watcher._bridge_retry_at = 0.0

    watcher._ensure_bridge()

    assert watcher.bridge is not None


def test_engine_failure_is_not_reported_as_history_failure(tmp_path, monkeypatch):
    config = _config(tmp_path)
    watcher = BackgroundWatcher(config)
    statuses = []
    watcher.on_status = lambda waiting, failed, error, missing: statuses.append(error)

    def fail_sorter(*args, **kwargs):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr("fileorganizer.background_watcher.sort_folder", fail_sorter)
    watcher.scan_once()

    assert watcher.engine_failed is True
    assert watcher.history_failed is False
    assert "engine error" in statuses[-1]


def test_unreadable_folder_is_reported_in_tray_status(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    statuses = []
    watcher = BackgroundWatcher(
        config,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            missing
        ),
    )
    real_scandir = ai_sorter.os.scandir

    def failing_scandir(path):
        if Path(path) == downloads:
            raise PermissionError("access denied")
        return real_scandir(path)

    monkeypatch.setattr(ai_sorter.os, "scandir", failing_scandir)

    watcher.scan_once()

    assert "access denied" in statuses[-1]


def test_missing_watch_folder_is_reported(tmp_path):
    missing = tmp_path / "Missing"
    config = AppConfig(
        watch_folders=[str(missing)],
        min_file_age_seconds=0,
    )
    statuses = []
    watcher = BackgroundWatcher(
        config,
        on_status=lambda waiting, failed, error, missing_csv: statuses.append(
            missing_csv
        ),
    )

    watcher.scan_once()

    assert str(missing) in statuses[-1]


def test_permanent_move_error_stops_retrying_and_reports_failed(tmp_path, monkeypatch):
    from fileorganizer.safe_move import PermanentMoveError

    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    (downloads / "too_long.pdf").write_text("demo", encoding="utf-8")

    attempts = []

    def fail_permanently(_source, _destination):
        attempts.append(1)
        raise PermanentMoveError("Path is too long for Windows")

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", fail_permanently)

    statuses = []
    watcher = BackgroundWatcher(
        config,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    assert watcher.scan_once() == []
    assert watcher.scan_once() == []
    assert attempts == [1]
    assert statuses[-1][0] == 0
    assert statuses[-1][1] == 1
    assert "too long" in statuses[-1][2].lower()


def test_unsafe_watch_folder_is_ignored(tmp_path):
    unsafe_watch = Path.cwd().anchor
    safe_watch = tmp_path / "Downloads"
    safe_watch.mkdir()
    docs = tmp_path / "Docs"
    (safe_watch / "report.pdf").write_text("demo", encoding="utf-8")

    config = AppConfig(
        watch_folders=[unsafe_watch, str(safe_watch)],
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )
    watcher = BackgroundWatcher(config)

    assert len(watcher.invalid_watch_folders) == 1
    assert watcher.watch_folders == [str(safe_watch)]
    moved = watcher.scan_once()
    assert [item["filename"] for item in moved] == ["report.pdf"]


class _FailingBridge:
    def __init__(self, permanent: bool) -> None:
        self.last_error = "project row was deleted"
        self.last_error_permanent = permanent
        self.calls = []

    def log_document(self, **kwargs):
        self.calls.append(kwargs)
        return None


def _queued_history(tmp_path, count=2):
    history = MoveHistory(str(tmp_path / "history.db"))
    record_ids = []
    for index in range(count):
        name = f"report-{index}.pdf"
        record_id = history.record_move(
            str(tmp_path / "Downloads" / name),
            str(tmp_path / "Docs" / name),
            "Documents",
            ".pdf",
        )
        assert record_id is not None
        assert history.queue_dashboard_log(
            record_id,
            1,
            1,
            name,
            str(tmp_path / "Docs" / name),
            "GENERAL",
            ".pdf",
        )
        record_ids.append(record_id)
    return history, record_ids


def test_permanent_dashboard_failure_does_not_block_later_rows(tmp_path):
    config = _config(tmp_path)
    history, record_ids = _queued_history(tmp_path)
    lost = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_dashboard_lost=lambda *args: lost.append(args),
    )
    bridge = _FailingBridge(permanent=True)
    watcher.bridge = bridge

    watcher._flush_dashboard_retries()

    assert len(bridge.calls) == len(record_ids)
    assert history.pending_dashboard_logs() == []
    assert all(
        history.get(record_id)["dashboard_pending"] == 0
        for record_id in record_ids
    )
    assert watcher.dashboard_lost_count == len(record_ids)
    assert len(lost) == len(record_ids)
    assert all(reason == "permanent failure" for _, reason, _ in lost)
    assert history.dashboard_lost_count() == len(record_ids)


def test_dashboard_retry_limit_reports_rows_as_lost(tmp_path):
    config = _config(tmp_path)
    history, record_ids = _queued_history(tmp_path)
    lost = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_dashboard_lost=lambda *args: lost.append(args),
    )
    bridge = _FailingBridge(permanent=False)
    watcher.bridge = bridge
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE dashboard_retry SET attempts = ?",
            (MAX_DASHBOARD_RETRY_ATTEMPTS - 1,),
        )
        connection.commit()

    watcher._flush_dashboard_retries()

    assert len(bridge.calls) == len(record_ids)
    assert history.pending_dashboard_logs() == []
    assert watcher.dashboard_lost_count == len(record_ids)
    assert len(lost) == len(record_ids)
    assert all(reason == "retry limit reached" for _, reason, _ in lost)
    assert history.dashboard_lost_count() == len(record_ids)


def test_transient_dashboard_failure_is_retried_later(tmp_path):
    config = _config(tmp_path)
    history, record_ids = _queued_history(tmp_path)
    watcher = BackgroundWatcher(config, history=history)
    bridge = _FailingBridge(permanent=False)
    watcher.bridge = bridge

    watcher._flush_dashboard_retries()

    # The bridge is dropped until the retry delay passes, and both rows stay
    # queued with an attempt recorded.
    assert watcher.bridge is None
    assert len(bridge.calls) == 1
    pending = history.pending_dashboard_logs()
    assert [item["history_id"] for item in pending] == record_ids
    assert pending[0]["attempts"] == 1
    assert "deleted" in pending[0]["last_error"]
    assert watcher.dashboard_lost_count == 0


def test_undone_move_is_not_logged_to_dashboard(tmp_path):
    import sqlite3

    config = _config(tmp_path)
    history, record_ids = _queued_history(tmp_path, count=1)
    with sqlite3.connect(history.db_path) as connection:
        connection.execute(
            "UPDATE move_history SET status = 'UNDONE' WHERE id = ?",
            (record_ids[0],),
        )
    watcher = BackgroundWatcher(config, history=history)
    bridge = _FailingBridge(permanent=False)
    watcher.bridge = bridge

    watcher._flush_dashboard_retries()

    assert bridge.calls == []
    assert history.pending_dashboard_logs() == []


def test_unavailable_folder_with_a_scan_error_is_counted_once(tmp_path):
    missing = tmp_path / "Missing"
    config = AppConfig(
        watch_folders=[str(missing)],
        min_file_age_seconds=0,
    )
    watcher = BackgroundWatcher(config)
    watcher.folder_errors = {str(missing): "permission denied"}

    problems = watcher._unavailable_folders()

    assert problems == [f"{missing} (unavailable)"]
