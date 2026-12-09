from PyQt6.QtCore import QLockFile

import fileorganizer.main as main


def test_instance_lock_blocks_second_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    lock_path = main.instance_lock_path()
    first = QLockFile(lock_path)
    assert first.tryLock(100)
    try:
        second = QLockFile(lock_path)
        assert not second.tryLock(0)
    finally:
        first.unlock()


def test_instance_lock_directory_is_created(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    lock_path = main.instance_lock_path()

    assert lock_path.startswith(str(tmp_path / "FileOrganizerStealth"))
    assert (tmp_path / "FileOrganizerStealth").is_dir()
