"""Exercise preview decisions without running a resident watcher."""

from pathlib import Path

import pytest

from fileorganizer import app as tray
from fileorganizer.ai_sorter import sort_folder
from fileorganizer.config_store import AppConfig
from fileorganizer.history import MoveHistory


@pytest.fixture
def preview(app, tmp_path, monkeypatch):
    requests = []
    watching = []
    config = AppConfig(watch_folders=[str(tmp_path / "inbox")])
    monkeypatch.setattr(tray.FileOrganizerApp, "load_config", lambda self: config)
    monkeypatch.setattr(tray.FileOrganizerApp, "save_config", lambda self, cfg: None)
    monkeypatch.setattr(tray, "HISTORY_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(tray.PreviewThread, "start", lambda thread: requests.append(thread))
    monkeypatch.setattr(tray.WatcherThread, "start", lambda thread: watching.append(thread.watcher.watch_folders))
    organizer = tray.FileOrganizerApp(app)
    try:
        yield organizer, requests, watching
    finally:
        organizer.tray.hide()
        organizer.ui_parent.close()
        organizer.history.close()


def test_unavailable_folder_waits_for_scan_now(preview, tmp_path):
    organizer, requests, watching = preview
    requests[0].run()
    organizer._preview_finished()
    assert len(requests) == 1
    assert organizer.preview_required
    assert not watching
    assert not organizer.config.previewed_watch_folders

    (tmp_path / "inbox").mkdir()
    organizer.scan_now()
    requests[1].run()
    assert watching == [[str(tmp_path / "inbox")]]
    assert not organizer.preview_required


def test_partial_preview_only_watches_completed_folders(preview, tmp_path):
    organizer, requests, watching = preview
    online = tmp_path / "inbox"
    online.mkdir()
    offline = tmp_path / "offline"
    organizer.config.watch_folders.append(str(offline))
    requests[0].unseen_folders.append(str(offline))
    requests[0].run()
    organizer._preview_finished()
    assert len(requests) == 1
    assert watching == [[str(online)]]
    assert organizer.config.previewed_watch_folders == [str(online)]
    assert organizer.preview_required

    offline.mkdir()
    organizer.scan_now()
    organizer._watcher_finished(organizer.thread)
    requests[1].run()
    assert watching[-1] == [str(online), str(offline)]
    assert not organizer.preview_required


def test_incomplete_listing_cannot_approve_folder(preview, tmp_path, monkeypatch):
    organizer, requests, watching = preview
    folder = tmp_path / "inbox"
    folder.mkdir()
    (folder / "existing.pdf").write_text("untouched")
    real_scandir = tray.os.scandir
    calls = 0

    def interrupted(path):
        nonlocal calls
        if path == str(folder):
            calls += 1
            raise PermissionError("no longer accessible")
        return real_scandir(path)

    monkeypatch.setattr(tray.os, "scandir", interrupted)
    monkeypatch.setattr(tray.PreviewDialog, "exec", lambda dialog: dialog.organize_existing())
    requests[0].run()
    assert calls == 1
    assert not watching
    assert organizer.preview_required
    assert not organizer.config.previewed_watch_folders


def test_cancel_does_not_reopen_dialog(preview, tmp_path, monkeypatch):
    organizer, requests, watching = preview
    folder = tmp_path / "inbox"
    folder.mkdir()
    (folder / "notes.txt").write_text("hello")
    monkeypatch.setattr(tray.PreviewDialog, "exec", lambda dialog: dialog.reject())
    requests[0].run()
    organizer._preview_finished()
    assert organizer.preview_required
    assert len(requests) == 1
    assert not watching


def test_only_skipped_files_still_offer_a_choice(preview, tmp_path, monkeypatch):
    organizer, requests, watching = preview
    folder = tmp_path / "inbox"
    folder.mkdir()
    pending = folder / "file.pdf.crdownload"
    pending.write_text("partial")
    monkeypatch.setattr(tray.PreviewDialog, "exec", lambda dialog: dialog.leave_existing())
    requests[0].run()
    assert organizer.history.is_excluded(pending)
    assert watching == [[str(folder)]]


@pytest.mark.parametrize("policy", ["rename", "skip", "overwrite"])
def test_shared_destination_matches_real_scan(app, tmp_path, policy):
    folders = [tmp_path / "a", tmp_path / "b"]
    for folder in folders:
        folder.mkdir()
        (folder / "notes.pdf").write_text(folder.name)
    dest = tmp_path / "out"
    config = AppConfig(
        watch_folders=list(map(str, folders)),
        routing_map={"Documents": str(dest)},
        use_chronological=False,
        duplicate_policy=policy,
    )
    history = MoveHistory(tmp_path / "history.db")
    worker = tray.PreviewThread(config, config.watch_folders, history)
    plan = []
    worker.preview_ready.connect(lambda actions, *_: plan.extend(actions))
    worker.run()
    assert not dest.exists()
    actual = []
    for folder in folders:
        actual.extend(sort_folder(
            folder, routing_map=config.routing_map, use_chronological=False,
            duplicate_policy=policy, min_file_age_seconds=0,
        ))

    def moves(actions):
        return [(a["source_path"], Path(a["dest_path"]), a["overwrite"]) for a in actions]

    assert actual
    assert moves(plan) == moves(actual)
