import datetime
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

import fileorganizer.ai_sorter as ai_sorter
from fileorganizer.ai_sorter import get_unique_path, resolve_metadata, sort_folder


def _age_file(path: Path, seconds: int = 3600) -> None:
    """Backdate a file so is_file_stable() doesn't wait a full second."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def test_custom_extension_map_overrides_builtin_categories(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "mockup.psd"
    source.write_text("demo", encoding="utf-8")
    _age_file(source)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        extension_map={".psd": "Documents", "json": "Documents"},
    )

    assert [action["filename"] for action in actions] == ["mockup.psd"]
    assert (docs / "mockup.psd").is_file()
    assert actions[0]["base_category"] == "Documents"


def test_sort_by_extension_uses_custom_extension_folder(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "mockup.psd"
    source.write_text("demo", encoding="utf-8")
    _age_file(source)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Images": str(docs)},
        extension_map={".psd": "Images"},
        sort_by_extension=True,
    )

    assert (docs / "PSD" / "mockup.psd").is_file()
    assert actions[0]["base_category"] == "Images"


def test_sort_folder_routes_categories_and_ignores_junk(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    images = tmp_path / "Images"

    for name in ["report.pdf", "photo.png", "archive.zip", "unknown.xyz", "partial.pdf.part", "README"]:
        path = downloads / name
        path.write_text("demo", encoding="utf-8")
        _age_file(path)
    (downloads / "existing-folder").mkdir()

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs), "Images": str(images)},
        sort_by_extension=False,
    )

    assert {action["filename"] for action in actions} == {
        "report.pdf", "photo.png", "archive.zip", "unknown.xyz"
    }
    assert (docs / "report.pdf").is_file()
    assert (images / "photo.png").is_file()
    assert (downloads / "Archives" / "archive.zip").is_file()
    assert (downloads / "Others" / "unknown.xyz").is_file()
    assert (downloads / "partial.pdf.part").is_file()
    assert (downloads / "README").is_file()
    assert (downloads / "existing-folder").is_dir()


def test_sort_by_extension_uses_chronological_folder_and_unique_name(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("new", encoding="utf-8")
    stamp = datetime.datetime(2024, 3, 15, 12, 0).timestamp()
    os.utime(source, (stamp, stamp))

    target_dir = docs / "PDF" / "2024" / "03-March"
    target_dir.mkdir(parents=True)
    (target_dir / "report.pdf").write_text("old", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=True,
        routing_map={"Documents": str(docs)},
        sort_by_extension=True,
    )

    assert len(actions) == 1
    assert Path(actions[0]["dest_path"]) == target_dir / "report (1).pdf"
    assert (target_dir / "report (1).pdf").read_text(encoding="utf-8") == "new"
    assert (target_dir / "report.pdf").read_text(encoding="utf-8") == "old"


def test_chronological_folder_uses_unknown_date_for_unrepresentable_mtime():
    assert (
        ai_sorter._chronological_subfolder(1e20)
        == ai_sorter.CHRONOLOGICAL_UNKNOWN_FOLDER
    )


def test_format_mtime_falls_back_to_a_raw_value_when_needed():
    assert ai_sorter._format_mtime(0)
    assert ai_sorter._format_mtime(1e20) == repr(1e20)


def test_move_failure_does_not_abort_other_files(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    for name in ["bad.pdf", "good.pdf"]:
        path = downloads / name
        path.write_text("demo", encoding="utf-8")
        _age_file(path)

    real_move = ai_sorter.move_no_overwrite

    def flaky_move(source, destination):
        if Path(source).name == "bad.pdf":
            raise OSError("file is locked")
        return real_move(source, destination)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", flaky_move)
    errors = []

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        sort_by_extension=False,
        on_error=lambda path, error: errors.append((Path(path).name, str(error))),
    )

    assert [action["filename"] for action in actions] == ["good.pdf"]
    assert (downloads / "bad.pdf").is_file()
    assert (docs / "good.pdf").is_file()
    assert errors == [("bad.pdf", "file is locked")]


def test_resolve_metadata_matches_whole_words_and_document_type():
    projects = [
        {"project_id": 1, "project_name": "Acme", "client_id": 2, "client_name": "Bob"},
        {"project_id": 2, "project_name": "App", "client_id": 3, "client_name": "Carol"},
    ]

    assert resolve_metadata("Acme invoice 2024.pdf", projects) == ("INVOICE", 1, 2, "Acme")
    assert resolve_metadata("Bob contract.pdf", projects) == ("CONTRACT", 1, 2, "Acme")
    assert resolve_metadata("Apple logo.png", projects) == ("ASSET", None, None, None)
    assert resolve_metadata("random design.txt", projects) == ("ASSET", None, None, None)


def test_get_unique_path_increments_counter(tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_text("source", encoding="utf-8")
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    (target_dir / "photo.jpg").write_text("1", encoding="utf-8")
    (target_dir / "photo (1).jpg").write_text("2", encoding="utf-8")

    assert get_unique_path(target_dir, source) == target_dir / "photo (2).jpg"


def test_fit_unique_filename_respects_the_component_limit():
    base_name = "a" * 250

    fitted = ai_sorter._fit_unique_filename(base_name, ".pdf", 1)

    assert fitted.endswith(" (1).pdf")
    assert ai_sorter._utf16_units(fitted) <= ai_sorter.MAX_FILENAME_UNITS


def test_get_unique_path_shortens_a_long_name(tmp_path, monkeypatch):
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    source = target_dir / ("a" * 250 + ".pdf")
    reserved = {source}
    # Avoid relying on long-path support just to make Path.exists() return
    # False; the reserved set forces the collision path deterministically.
    monkeypatch.setattr(Path, "exists", lambda self: False)

    destination = get_unique_path(target_dir, source, reserved)

    assert destination != source
    assert destination.name.endswith(" (1).pdf")
    assert ai_sorter._utf16_units(destination.name) <= ai_sorter.MAX_FILENAME_UNITS


def test_get_unique_path_preserves_a_compound_suffix_when_shortening(tmp_path, monkeypatch):
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    source = target_dir / ("a" * 250 + ".tar.gz")
    reserved = {source}
    monkeypatch.setattr(Path, "exists", lambda self: False)

    destination = get_unique_path(
        target_dir,
        source,
        reserved,
        compound_suffixes=(".tar.gz",),
    )

    assert destination.name.endswith(" (1).tar.gz")
    assert ai_sorter._utf16_units(destination.name) <= ai_sorter.MAX_FILENAME_UNITS


def _aged_file(folder: Path, name: str, content: str = "demo") -> Path:
    path = folder / name
    path.write_text(content, encoding="utf-8")
    _age_file(path)
    return path


def test_duplicate_policy_skip_keeps_existing_file(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = _aged_file(downloads, "report.pdf", "new")
    existing = docs / "report.pdf"
    existing.write_text("old", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        duplicate_policy="skip",
    )

    assert actions == []
    assert existing.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"


def test_duplicate_policy_overwrite_keeps_a_recoverable_backup(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = _aged_file(downloads, "report.pdf", "new")
    existing = docs / "report.pdf"
    existing.write_text("old", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        duplicate_policy="overwrite",
    )

    assert len(actions) == 1
    assert not source.exists()
    assert existing.read_text(encoding="utf-8") == "new"
    backup = Path(actions[0]["backup_path"])
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == "old"


def test_overwrite_backup_is_stored_under_local_app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    docs.mkdir()
    _aged_file(downloads, "report.pdf", "new")
    (docs / "report.pdf").write_text("old", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        duplicate_policy="overwrite",
    )

    backup = Path(actions[0]["backup_path"])
    expected_root = tmp_path / "Local" / "FileOrganizer" / "backups"
    assert expected_root in backup.parents
    assert tmp_path / "Roaming" not in backup.parents


def test_repeated_skips_are_logged_only_once(tmp_path, caplog):
    ai_sorter.reset_skip_log_cache()
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, "draft-invoice.pdf")
    caplog.set_level(logging.INFO, logger="fileorganizer")

    for _ in range(3):
        actions = sort_folder(
            downloads,
            use_chronological=False,
            routing_map={"Documents": str(docs)},
            ignore_patterns=["draft-*"],
        )
        assert actions == []

    records = [
        record
        for record in caplog.records
        if "Skipping 'draft-invoice.pdf'" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO


def test_ignore_patterns_keep_matching_files_in_place(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, "draft-invoice.pdf")
    _aged_file(downloads, "final-invoice.pdf")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        ignore_patterns=["draft-*"],
    )

    assert [action["filename"] for action in actions] == ["final-invoice.pdf"]
    assert (downloads / "draft-invoice.pdf").is_file()
    assert (docs / "final-invoice.pdf").is_file()


def test_hidden_files_are_skipped(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, ".secret.pdf")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        ignore_hidden=True,
    )

    assert actions == []
    assert (downloads / ".secret.pdf").is_file()


def test_hidden_files_can_be_sorted_when_enabled(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, ".secret.pdf")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        ignore_hidden=False,
    )

    assert [action["filename"] for action in actions] == [".secret.pdf"]
    assert (docs / ".secret.pdf").is_file()


def test_cloud_only_attribute_detection():
    assert ai_sorter._is_cloud_only(
        SimpleNamespace(st_file_attributes=ai_sorter.FILE_ATTRIBUTE_RECALL_ON_OPEN)
    )
    assert ai_sorter._is_cloud_only(
        SimpleNamespace(
            st_file_attributes=ai_sorter.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
        )
    )
    assert ai_sorter._is_cloud_only(
        SimpleNamespace(st_file_attributes=ai_sorter.FILE_ATTRIBUTE_OFFLINE)
    )
    assert not ai_sorter._is_cloud_only(
        SimpleNamespace(st_file_attributes=0x20)
    )
    assert not ai_sorter._is_cloud_only(SimpleNamespace())


def test_cloud_only_files_are_skipped_by_default(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "report.pdf")
    monkeypatch.setattr(ai_sorter, "_is_cloud_only", lambda stat_result: True)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert actions == []
    assert source.is_file()
    assert not docs.exists()


def test_cloud_only_files_can_be_sorted_when_disabled(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, "report.pdf")
    monkeypatch.setattr(ai_sorter, "_is_cloud_only", lambda stat_result: True)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
        skip_cloud_only=False,
    )

    assert [action["filename"] for action in actions] == ["report.pdf"]
    assert (docs / "report.pdf").is_file()


def test_overwrite_does_not_replace_a_cloud_only_destination(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = _aged_file(downloads, "report.pdf", "new")
    destination = docs / "report.pdf"
    destination.write_text("old", encoding="utf-8")
    monkeypatch.setattr(
        ai_sorter,
        "_is_cloud_only_path",
        lambda path: Path(path) == destination,
    )

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        duplicate_policy="overwrite",
        min_file_age_seconds=0,
    )

    assert actions == []
    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"


def test_only_exact_app_owned_files_are_protected(tmp_path, monkeypatch):
    appdata = tmp_path / "AppData"
    project = tmp_path / "Project"
    appdata.mkdir()
    project.mkdir()
    monkeypatch.setattr(ai_sorter, "app_data_dir", lambda: appdata)
    monkeypatch.setattr(ai_sorter, "project_root", lambda: project)

    for name in (
        "config.json",
        "history.db",
        "fileorganizer.log",
        "stealth_organizer.log",
    ):
        _aged_file(appdata, name)
        _aged_file(project, name)
    _aged_file(project, "fileorganizer.log.1")
    _aged_file(project, "stealth_organizer.log.1")

    assert sort_folder(
        appdata,
        use_chronological=False,
        routing_map={"Code": str(tmp_path / "Docs")},
        min_file_age_seconds=0,
    ) == []

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, "config.json")
    _aged_file(downloads, "history.db")
    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Code": str(docs), "Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert {action["filename"] for action in actions} == {
        "config.json", "history.db"
    }


def test_new_files_wait_for_settle_window(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "fresh.pdf"
    source.write_text("demo", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=60,
    )

    assert actions == []
    assert source.is_file()
    assert not docs.exists()


def test_actions_include_source_path(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "report.pdf")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
    )

    assert actions[0]["source_path"] == str(source)
    assert actions[0]["dest_path"] == str(docs / "report.pdf")


def test_symlinks_are_skipped(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    target = tmp_path / "target.pdf"
    target.write_text("demo", encoding="utf-8")
    link = downloads / "link.pdf"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        import pytest
        pytest.skip("Symlink creation is not permitted on this machine")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert actions == []
    assert link.is_symlink()
    assert not (docs / "link.pdf").exists()


def test_on_moved_callback_receives_each_action(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    for name in ("a.pdf", "b.pdf"):
        _aged_file(downloads, name)
    seen = []

    sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        on_moved=seen.append,
    )

    assert {item["filename"] for item in seen} == {"a.pdf", "b.pdf"}
    assert all(Path(item["dest_path"]).is_file() for item in seen)


def test_on_moved_failure_does_not_stop_later_files(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    for name in ("a.pdf", "b.pdf"):
        _aged_file(downloads, name)
    seen = []

    def failing_callback(data):
        if data["filename"] == "a.pdf":
            raise RuntimeError("history database unavailable")
        seen.append(data["filename"])

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        on_moved=failing_callback,
    )

    assert {action["filename"] for action in actions} == {"a.pdf", "b.pdf"}
    assert (docs / "a.pdf").is_file()
    assert (docs / "b.pdf").is_file()
    assert seen == ["b.pdf"]


def test_should_attempt_can_skip_files(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "report.pdf")
    checked = []

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        should_attempt=lambda path: checked.append(path) or False,
    )

    assert actions == []
    assert checked == [str(source)]
    assert source.is_file()
    assert not docs.exists()

def test_compound_suffix_is_preserved_when_renaming(tmp_path):
    source = tmp_path / "archive.tar.gz"
    source.write_text("source", encoding="utf-8")
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    (target_dir / "archive.tar.gz").write_text("1", encoding="utf-8")
    (target_dir / "archive (1).tar.gz").write_text("2", encoding="utf-8")

    assert get_unique_path(target_dir, source) == target_dir / "archive (2).tar.gz"


def test_custom_compound_extension_is_routed_and_renamed(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    docs.mkdir()
    source = _aged_file(downloads, "archive.tar.gz")
    (docs / "archive.tar.gz").write_text("existing", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        extension_map={".tar.gz": "Documents"},
        min_file_age_seconds=0,
    )

    assert len(actions) == 1
    assert actions[0]["file_type"] == ".tar.gz"
    assert actions[0]["base_category"] == "Documents"
    assert Path(actions[0]["dest_path"]) == docs / "archive (1).tar.gz"
    assert (docs / "archive (1).tar.gz").read_text(encoding="utf-8") == "demo"
    assert not source.exists()


def test_future_dated_file_is_not_moved(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "tomorrow.pdf")
    future = time.time() + 86_400
    os.utime(source, (future, future))

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert actions == []
    assert source.is_file()
    assert not docs.exists()


def test_all_incomplete_download_suffixes_are_skipped(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    names = [
        "download.!ut",
        "download.bc!",
        "download.fdmdownload",
        "download.partial",
        "download.crdownload",
    ]
    for name in names:
        _aged_file(downloads, name)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert actions == []
    for name in names:
        assert (downloads / name).is_file()


def test_partial_download_sibling_blocks_move(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "report.pdf")
    (downloads / "report.pdf.crdownload").write_text("partial", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert actions == []
    assert source.is_file()


def test_reserved_extension_folder_name_is_sanitized(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    source = downloads / "legacy.con"
    source.write_text("demo", encoding="utf-8")
    _age_file(source)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        sort_by_extension=True,
        min_file_age_seconds=0,
    )

    assert len(actions) == 1
    assert Path(actions[0]["dest_path"]).parent.name == "_CON"


def test_dry_run_previews_without_moving_files(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = _aged_file(downloads, "report.pdf")

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
        dry_run=True,
    )

    assert len(actions) == 1
    assert actions[0]["dest_path"] == str(docs / "report.pdf")
    assert source.is_file()
    assert not docs.exists()


def test_rename_policy_recovers_when_destination_appears_mid_move(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    _aged_file(downloads, "report.pdf")
    real_move = ai_sorter.move_no_overwrite
    raced = {"done": False}

    def racing_move(source_path, destination_path):
        if not raced["done"]:
            raced["done"] = True
            Path(destination_path).write_text("raced", encoding="utf-8")
            raise FileExistsError("destination appeared")
        return real_move(source_path, destination_path)

    monkeypatch.setattr(ai_sorter, "move_no_overwrite", racing_move)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        min_file_age_seconds=0,
    )

    assert len(actions) == 1
    assert Path(actions[0]["dest_path"]).name == "report (1).pdf"
    assert (docs / "report (1).pdf").read_text(encoding="utf-8") == "demo"


def test_document_types_use_whole_tokens():
    assert resolve_metadata("calendar.pdf", [])[0] == "GENERAL"
    assert resolve_metadata("agenda.pdf", [])[0] == "GENERAL"
    assert resolve_metadata("billboard.png", [])[0] == "GENERAL"
    assert resolve_metadata("logout.txt", [])[0] == "GENERAL"
    assert resolve_metadata("designation.pdf", [])[0] == "GENERAL"
    assert resolve_metadata("invoice.pdf", [])[0] == "INVOICE"


def test_underscores_are_project_match_boundaries():
    projects = [
        {"project_id": 1, "project_name": "Acme", "client_id": 2, "client_name": "Bob"},
    ]

    assert resolve_metadata("Acme_Invoice_001.pdf", projects) == (
        "INVOICE", 1, 2, "Acme"
    )


def test_project_matching_handles_spaces_and_arabic_boundaries():
    projects = [
        {
            "project_id": 7,
            "project_name": "مشروع النور",
            "client_id": 3,
            "client_name": "شركة النور",
        },
    ]

    assert resolve_metadata("تقرير_مشروع_النور.pdf", projects) == (
        "GENERAL", 7, 3, "مشروع النور"
    )
    # Vocalizing the same name must not break the match.
    assert resolve_metadata("مَشْرُوعُ_النُّور.pdf", projects)[1] == 7


def test_ambiguous_client_match_is_left_unassigned():
    projects = [
        {"project_id": 1, "project_name": "One", "client_id": 2, "client_name": "Bob"},
        {"project_id": 2, "project_name": "Two", "client_id": 2, "client_name": "Bob"},
    ]

    assert resolve_metadata("Bob invoice.pdf", projects) == (
        "INVOICE", None, None, None
    )
    assert resolve_metadata("Two invoice.pdf", projects) == (
        "INVOICE", 2, 2, "Two"
    )
