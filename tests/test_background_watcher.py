from background_watcher import BackgroundWatcher
from config_store import AppConfig
from history import MoveHistory


def test_scan_once_moves_file_and_records_history(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("demo", encoding="utf-8")

    config = AppConfig(
        watch_folders=[str(downloads)],
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        sort_by_extension=False,
        duplicate_policy="rename",
        ignore_patterns=[],
        ignore_hidden=True,
        min_file_age_seconds=0,
    )
    history = MoveHistory(str(tmp_path / "history.db"))
    messages = []
    watcher = BackgroundWatcher(
        config,
        history=history,
        on_file_organized=messages.append,
    )

    watcher.scan_once()

    destination = docs / "report.pdf"
    assert destination.is_file()
    assert not source.exists()
    records = history.recent()
    assert len(records) == 1
    assert records[0]["source_path"] == str(source)
    assert records[0]["dest_path"] == str(destination)
    assert records[0]["file_name"] == "report.pdf"
    assert messages == ["report.pdf → General"]


def test_scan_once_skips_missing_watch_folders(tmp_path):
    config = AppConfig(watch_folders=[str(tmp_path / "Missing")], min_file_age_seconds=0)
    history = MoveHistory(str(tmp_path / "history.db"))
    watcher = BackgroundWatcher(config, history=history)

    watcher.scan_once()

    assert history.recent() == []


def test_stop_before_start_returns_immediately(tmp_path):
    import threading

    config = AppConfig(watch_folders=[str(tmp_path)], min_file_age_seconds=0)
    watcher = BackgroundWatcher(config)
    watcher.stop()

    thread = threading.Thread(target=watcher.start_watching, daemon=True)
    thread.start()
    thread.join(timeout=2)

    assert not thread.is_alive()
