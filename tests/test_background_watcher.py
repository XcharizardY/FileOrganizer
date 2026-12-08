from pathlib import Path

import ai_sorter
from background_watcher import BackgroundWatcher
from config_store import AppConfig
from history import MoveHistory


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


def test_history_write_failure_pauses_further_moves(tmp_path, monkeypatch):
    config = _config(tmp_path)
    downloads = Path(config.watch_folders[0])
    for name in ("a.pdf", "b.pdf"):
        (downloads / name).write_text("demo", encoding="utf-8")

    history = MoveHistory(str(tmp_path / "history.db"))
    monkeypatch.setattr(history, "record_move", lambda **kwargs: None)
    statuses = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_status=lambda waiting, failed, error, missing: statuses.append(
            (waiting, failed, error, missing)
        ),
    )

    moved_first = watcher.scan_once()
    assert len(moved_first) == 1
    assert watcher.history_failed is True
    assert "history" in statuses[-1][2].lower()

    moved_second = watcher.scan_once()
    assert moved_second == []
    assert len(list(downloads.glob("*.pdf"))) == 1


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
