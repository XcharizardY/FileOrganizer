from pathlib import Path

from fileorganizer.retry_tracker import RetryTracker


def _make_file(tmp_path, name="report.pdf", content="demo"):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_backoff_schedule_grows_and_caps(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0])
    source = _make_file(tmp_path)

    assert tracker.should_attempt(source)
    expected = [5, 15, 60, 300, 900, 900]
    for delay in expected:
        _attempts, actual_delay = tracker.record_failure(source, OSError("locked"))
        assert actual_delay == delay
        assert tracker.pending_count() == 1
        assert not tracker.should_attempt(source)
        now[0] += delay
        assert tracker.should_attempt(source)


def test_success_and_pruning_clear_tracker(tmp_path):
    tracker = RetryTracker()
    source = _make_file(tmp_path)

    tracker.record_failure(source, OSError("locked"))
    assert tracker.pending_count() == 1
    assert "locked" in tracker.last_error()

    tracker.record_success(source)
    assert tracker.pending_count() == 0
    assert tracker.last_error() == ""

    tracker.record_failure(source, OSError("locked"))
    source.unlink()
    assert tracker.prune_missing() == 1
    assert tracker.pending_count() == 0


def test_changed_file_resets_backoff(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0])
    source = _make_file(tmp_path)

    tracker.record_failure(source, OSError("locked"))
    assert not tracker.should_attempt(source)

    source.write_text("still downloading", encoding="utf-8")

    assert tracker.should_attempt(source)
    assert tracker.pending_count() == 0


def test_retry_now_keeps_attempt_count(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0])
    source = _make_file(tmp_path)

    tracker.record_failure(source, OSError("locked"))
    tracker.reset_cooldowns()
    assert tracker.should_attempt(source)

    attempts, delay = tracker.record_failure(source, OSError("still locked"))
    assert attempts == 2
    assert delay == 15


def test_paths_are_normalized(tmp_path):
    tracker = RetryTracker()
    source = _make_file(tmp_path)

    tracker.record_failure(str(source), OSError("locked"))

    assert tracker.pending_count() == 1
    assert not tracker.should_attempt(Path(source))

def test_failed_files_stop_retrying_and_are_counted(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0], max_attempts=3)
    source = _make_file(tmp_path)

    for _ in range(3):
        _attempts, _delay = tracker.record_failure(source, OSError("permanent"))
        now[0] += 900

    assert tracker.failed_count() == 1
    assert tracker.waiting_count() == 0
    assert tracker.pending_count() == 1
    assert tracker.should_attempt(source) is False

    tracker.reset_cooldowns()

    assert tracker.failed_count() == 0
    attempts, delay = tracker.record_failure(source, OSError("still failing"))
    assert attempts == 1
    assert delay == 5


def test_changed_failed_file_becomes_eligible_again(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0], max_attempts=2)
    source = _make_file(tmp_path)

    for _ in range(2):
        tracker.record_failure(source, OSError("locked"))
        now[0] += 60
    assert tracker.should_attempt(source) is False

    source.write_text("a new version arrives", encoding="utf-8")

    assert tracker.should_attempt(source) is True
    assert tracker.failed_count() == 0


def test_last_error_is_the_newest_failure(tmp_path):
    now = [100.0]
    tracker = RetryTracker(clock=lambda: now[0])
    first = _make_file(tmp_path, "first.pdf")
    second = _make_file(tmp_path, "second.pdf")

    tracker.record_failure(first, OSError("first error"))
    now[0] += 1
    tracker.record_failure(second, OSError("second error"))

    assert tracker.last_error() == "second error"


def test_permanent_failure_stops_retrying_and_surfaces_error(tmp_path):
    tracker = RetryTracker()
    source = _make_file(tmp_path)

    tracker.record_permanent_failure(source, OSError("path too long"))

    assert tracker.should_attempt(source) is False
    assert tracker.failed_count() == 1
    assert tracker.waiting_count() == 0
    assert "path too long" in tracker.last_error()
