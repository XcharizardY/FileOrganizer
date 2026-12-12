import fileorganizer.app as app_module
from fileorganizer.app import FileOrganizerApp


class _FakeWatcherThread:
    def __init__(self) -> None:
        self.stop_requests = 0
        self.wait_calls = 0

    def request_stop(self) -> None:
        self.stop_requests += 1

    def wait(self) -> bool:
        self.wait_calls += 1
        return True


class _FakePreviewThread:
    def __init__(self, running: bool, failure_message: str = "") -> None:
        self.running = running
        self.interrupt_requests = 0
        self.wait_calls = 0
        self.failure_message = failure_message

    def requestInterruption(self) -> None:
        self.interrupt_requests += 1

    def isRunning(self) -> bool:
        return self.running

    def wait(self) -> bool:
        self.wait_calls += 1
        return True


def _empty_organizer(monkeypatch, events: list[str]) -> FileOrganizerApp:
    organizer = object.__new__(FileOrganizerApp)
    organizer._quitting = False
    organizer._pending_start = True
    organizer._preview_failure = ""
    organizer._preview_result_pending = False
    organizer.preview_thread = None
    organizer.thread = None
    monkeypatch.setattr(
        organizer, "update_tray_state", lambda: events.append("tray")
    )
    monkeypatch.setattr(organizer, "_finish_quit", lambda: events.append("finish"))
    return organizer


def test_quit_app_does_not_block_on_a_long_move(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    watcher = _FakeWatcherThread()
    organizer.thread = watcher

    organizer.quit_app()

    assert organizer._quitting is True
    assert organizer._pending_start is False
    assert watcher.stop_requests == 1
    assert organizer._force_quit_timer is not None
    # No wait/stop join happens on the interface thread, and shutdown waits
    # for the watcher's finished signal instead of exiting underneath it.
    assert events == ["tray"]

    organizer._watcher_finished(watcher)
    assert watcher.wait_calls == 1

    assert events == ["tray", "finish"]


def test_resume_during_preview_restarts_when_worker_finishes(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    organizer._quitting = False
    organizer.is_paused = False
    organizer.preview_required = True
    organizer._pending_start = True
    organizer._force_quit_timer = None
    organizer.start_watching = lambda: events.append("start")

    organizer._preview_finished()

    assert events == ["start"]
    assert organizer.preview_required is True


def test_quit_app_waits_for_a_running_preview(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    preview = _FakePreviewThread(running=True)
    organizer.preview_thread = preview

    organizer.quit_app()

    assert preview.interrupt_requests == 1
    assert events == ["tray"]

    organizer.preview_thread = None
    organizer._maybe_finish_quit()

    assert events == ["tray", "finish"]


def test_preview_failure_does_not_restart_the_worker(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    organizer.is_paused = False
    organizer.preview_required = True
    organizer._pending_start = True
    organizer._preview_failure = "folder vanished"
    organizer._force_quit_timer = None
    organizer.start_watching = lambda: events.append("start")

    organizer._preview_finished()

    assert events == ["tray"]
    assert organizer.preview_required is True
    assert organizer._pending_start is False


def test_preview_thread_failure_prevents_restart_even_before_the_signal(
    monkeypatch,
):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    organizer.is_paused = False
    organizer.preview_required = True
    organizer._pending_start = True
    organizer._force_quit_timer = None
    organizer.start_watching = lambda: events.append("start")
    organizer.preview_thread = _FakePreviewThread(
        running=False, failure_message="access denied"
    )

    organizer._preview_finished()

    assert events == ["tray"]
    assert organizer.preview_required is True
    assert organizer.preview_thread is None


def test_preview_finished_waits_for_a_pending_result(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    organizer.is_paused = False
    organizer.preview_required = True
    organizer._pending_start = True
    organizer._preview_result_pending = True
    organizer._force_quit_timer = None
    organizer.start_watching = lambda: events.append("start")

    organizer._preview_finished()

    assert events == []
    assert organizer.preview_thread is None


def test_force_quit_hides_the_tray_icon_before_exiting(monkeypatch):
    events: list[str] = []
    organizer = _empty_organizer(monkeypatch, events)
    organizer._quitting = True
    organizer.preview_thread = None
    organizer.thread = _FakeWatcherThread()
    organizer.ui_parent = None

    class _Tray:
        def __init__(self) -> None:
            self.hidden = 0
            self.visibility = []

        def hide(self) -> None:
            self.hidden += 1

        def setVisible(self, visible: bool) -> None:
            self.visibility.append(visible)

    class _App:
        def __init__(self) -> None:
            self.processed = 0

        def processEvents(self) -> None:
            self.processed += 1

    class _ExitCalled(Exception):
        pass

    tray = _Tray()
    qt_app = _App()
    organizer.tray = tray
    organizer.app = qt_app
    monkeypatch.setattr(
        app_module.QMessageBox,
        "question",
        lambda *args, **kwargs: app_module.QMessageBox.StandardButton.Yes,
    )

    def fake_exit(code: int) -> None:
        raise _ExitCalled(code)

    monkeypatch.setattr(app_module.os, "_exit", fake_exit)

    try:
        organizer._offer_force_quit()
    except _ExitCalled as error:
        assert error.args == (1,)
    else:
        raise AssertionError("Force quit did not exit")

    assert tray.hidden == 1
    assert tray.visibility == [False]
    assert qt_app.processed == 1
