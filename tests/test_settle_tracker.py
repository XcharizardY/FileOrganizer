import os

from fileorganizer.settle_tracker import SettleTracker


def _stat(path):
    return path.stat()


def test_old_file_needs_two_consistent_observations(tmp_path):
    source = tmp_path / "report.pdf"
    source.write_text("demo", encoding="utf-8")
    old = 1_000_000.0
    os.utime(source, (old, old))
    tracker = SettleTracker(10, clock=lambda: old + 3600)

    assert tracker.is_stable(source, _stat(source)) is False
    assert tracker.is_stable(source, _stat(source)) is True


def test_changed_size_resets_stability(tmp_path):
    source = tmp_path / "download.pdf"
    source.write_text("one", encoding="utf-8")
    now = [1_000_000.0]
    tracker = SettleTracker(10, clock=lambda: now[0])
    source.write_text("one", encoding="utf-8")
    os.utime(source, (now[0] - 60, now[0] - 60))

    assert tracker.is_stable(source, _stat(source)) is False
    source.write_text("one and more", encoding="utf-8")
    os.utime(source, (now[0] - 60, now[0] - 60))
    assert tracker.is_stable(source, _stat(source)) is False
    assert tracker.is_stable(source, _stat(source)) is True


def test_zero_settle_window_accepts_immediately(tmp_path):
    source = tmp_path / "report.pdf"
    source.write_text("demo", encoding="utf-8")

    assert SettleTracker(0).is_stable(source, _stat(source)) is True


def test_missing_files_are_pruned(tmp_path):
    source = tmp_path / "report.pdf"
    source.write_text("demo", encoding="utf-8")
    os.utime(source, (1_000_000, 1_000_000))
    tracker = SettleTracker(10, clock=lambda: 1_000_100)
    tracker.is_stable(source, _stat(source))

    source.unlink()

    assert tracker.prune_missing() == 1
