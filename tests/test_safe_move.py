import errno
from pathlib import Path

import pytest

import safe_move
from safe_move import PermanentMoveError, move_no_overwrite


def test_move_no_overwrite_moves_file(tmp_path):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")

    move_no_overwrite(source, destination)

    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "demo"


def test_move_no_overwrite_refuses_existing_destination(tmp_path):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("new", encoding="utf-8")
    destination.write_text("old", encoding="utf-8")

    with pytest.raises(FileExistsError):
        move_no_overwrite(source, destination)

    assert source.read_text(encoding="utf-8") == "new"
    assert destination.read_text(encoding="utf-8") == "old"


def test_copy_fallback_removes_source_after_verification(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")
    monkeypatch.setattr(safe_move, "_same_volume", lambda _a, _b: False)

    move_no_overwrite(source, destination)

    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "demo"


def test_failed_source_delete_removes_duplicate_destination(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")
    monkeypatch.setattr(safe_move, "_same_volume", lambda _a, _b: False)
    real_unlink = safe_move.os.unlink

    def failing_unlink(path):
        if Path(path) == source:
            raise OSError(errno.EACCES, "source is locked")
        return real_unlink(path)

    monkeypatch.setattr(safe_move.os, "unlink", failing_unlink)

    with pytest.raises(OSError):
        move_no_overwrite(source, destination)

    assert source.read_text(encoding="utf-8") == "demo"
    assert not destination.exists()


def test_long_windows_path_is_a_permanent_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_move.os, "name", "nt")
    source = tmp_path / "source.txt"
    source.write_text("demo", encoding="utf-8")
    destination = tmp_path / ("a" * 300)

    with pytest.raises(PermanentMoveError):
        move_no_overwrite(source, destination)
