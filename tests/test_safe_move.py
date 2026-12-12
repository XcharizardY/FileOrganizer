import errno
from pathlib import Path

import pytest

import fileorganizer.safe_move as safe_move
from fileorganizer.safe_move import PermanentMoveError, move_no_overwrite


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


def test_hard_link_move_rolls_back_if_source_unlink_fails(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")
    real_unlink = safe_move.os.unlink

    def failing_source_unlink(path):
        if Path(path) == source:
            raise OSError(errno.EACCES, "source is locked")
        return real_unlink(path)

    monkeypatch.setattr(safe_move.os, "unlink", failing_source_unlink)

    with pytest.raises(OSError):
        safe_move._hard_link_then_unlink(str(source), str(destination))

    assert source.read_text(encoding="utf-8") == "demo"
    assert not destination.exists()


def test_copy_fallback_removes_source_after_verification(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")
    monkeypatch.setattr(safe_move, "_same_volume", lambda _a, _b: False)

    move_no_overwrite(source, destination)

    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "demo"


def test_copy_fallback_rejects_source_mutation_during_copy(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("original", encoding="utf-8")
    monkeypatch.setattr(safe_move, "_same_volume", lambda _a, _b: False)
    real_fsync = safe_move.os.fsync

    def mutate_source(file_descriptor):
        real_fsync(file_descriptor)
        source.write_text("changed while copy was in progress", encoding="utf-8")

    monkeypatch.setattr(safe_move.os, "fsync", mutate_source)

    with pytest.raises(OSError, match="source changed"):
        move_no_overwrite(source, destination)

    assert source.read_text(encoding="utf-8") == "changed while copy was in progress"
    assert not destination.exists()
    assert list(tmp_path.glob(".fileorganizer-*.tmp")) == []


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


def test_copy_fallback_can_delete_a_read_only_source(tmp_path, monkeypatch):
    if __import__("os").name != "nt":
        pytest.skip("Read-only deletion handling is Windows-specific")
    import stat

    source = tmp_path / "readonly.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("demo", encoding="utf-8")
    source.chmod(stat.S_IREAD)
    monkeypatch.setattr(safe_move, "_same_volume", lambda _a, _b: False)

    move_no_overwrite(source, destination)

    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "demo"


def test_remove_file_clears_read_only_attribute(tmp_path):
    if __import__("os").name != "nt":
        pytest.skip("Read-only deletion handling is Windows-specific")
    import stat

    path = tmp_path / "readonly.txt"
    path.write_text("demo", encoding="utf-8")
    path.chmod(stat.S_IREAD)

    safe_move.remove_file(path)

    assert not path.exists()
