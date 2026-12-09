from pathlib import Path

from fileorganizer.destination_safety import (
    filter_routing_map,
    filter_watch_folders,
    normalize_path,
    validate_destination,
    validate_watch_folder,
)


def test_valid_destination_is_allowed(tmp_path):
    assert validate_destination(str(tmp_path / "Documents")) is None


def test_empty_and_relative_destinations_are_rejected():
    assert "empty" in validate_destination("")
    assert "absolute" in validate_destination("Documents")


def test_drive_root_is_rejected():
    root = Path.cwd().anchor

    error = validate_destination(root)

    assert error is not None
    assert "drive root" in error


def test_windows_directory_is_rejected(monkeypatch):
    monkeypatch.setenv("WINDIR", r"C:\Windows")

    error = validate_destination(r"C:\Windows\System32")

    assert error is not None
    assert "Windows" in error


def test_program_files_is_rejected(monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")

    error = validate_destination(r"C:\Program Files\SomeApp")

    assert error is not None
    assert "Program Files" in error


def test_program_data_is_rejected(monkeypatch):
    monkeypatch.setenv("ProgramData", r"C:\ProgramData")

    error = validate_destination(r"C:\ProgramData\SomeApp")

    assert error is not None
    assert "ProgramData" in error


def test_profile_root_is_rejected():
    error = validate_destination(str(Path.home()))

    assert error is not None
    assert "profile root" in error


def test_existing_file_is_rejected(tmp_path):
    destination = tmp_path / "report.pdf"
    destination.write_text("demo", encoding="utf-8")

    error = validate_destination(str(destination))

    assert error is not None
    assert "not a folder" in error


def test_filter_routing_map_keeps_only_safe_routes(tmp_path):
    safe_path = str(tmp_path / "Docs")
    unsafe_path = Path.cwd().anchor

    safe, problems = filter_routing_map(
        {"Documents": safe_path, "Images": unsafe_path}
    )

    assert safe == {"Documents": safe_path}
    assert len(problems) == 1
    assert "Images" in problems[0]


def test_normalize_path_expands_variables(monkeypatch, tmp_path):
    monkeypatch.setenv("ORGANIZER_TEST_DEST", str(tmp_path / "Docs"))

    assert normalize_path("%ORGANIZER_TEST_DEST%") == str(tmp_path / "Docs")


def test_device_and_admin_share_paths_are_rejected():
    assert validate_destination(r"\\?\C:\Windows") is not None
    assert validate_destination(r"\\server\C$") is not None
    assert "administrative" in validate_destination(r"\\server\C$")


def test_watch_folder_must_exist(tmp_path):
    error = validate_watch_folder(str(tmp_path / "missing"))

    assert error is not None
    assert "no longer exists" in error


def test_watch_folder_cannot_be_a_destination(tmp_path):
    watch = tmp_path / "Downloads"
    watch.mkdir()

    error = validate_watch_folder(
        str(watch), {"Documents": str(watch)}
    )

    assert error is not None
    assert "same as" in error


def test_overlapping_watch_folders_are_rejected(tmp_path):
    parent = tmp_path / "Downloads"
    child = parent / "Inbox"
    child.mkdir(parents=True)

    error = validate_watch_folder(
        str(parent), other_watch_folders=[str(child)]
    )

    assert error is not None
    assert "overlap" in error


def test_valid_watch_folder_is_allowed(tmp_path):
    watch = tmp_path / "Downloads"
    destination = tmp_path / "Documents"
    watch.mkdir()
    destination.mkdir()

    assert validate_watch_folder(
        str(watch), {"Documents": str(destination)}
    ) is None


def test_filter_watch_folders_rejects_unsafe_and_overlapping_but_keeps_missing(tmp_path):
    safe = tmp_path / "Downloads"
    nested = safe / "Sub"
    missing = tmp_path / "DisconnectedDrive"
    nested.mkdir(parents=True)

    valid, problems = filter_watch_folders(
        [Path.cwd().anchor, str(safe), str(nested), str(missing)],
        {"Documents": str(tmp_path / "Docs")},
    )

    assert valid == [str(safe), str(missing)]
    assert len(problems) == 2
