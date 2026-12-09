from fileorganizer.app import StealthOrganizer


class _FakeWatcherThread:
    def __init__(self) -> None:
        self.stop_requests = 0

    def request_stop(self) -> None:
        self.stop_requests += 1


class _FakePreviewThread:
    def __init__(self, running: bool) -> None:
        self.running = running
        self.interrupt_requests = 0

    def requestInterruption(self) -> None:
        self.interrupt_requests += 1

    def isRunning(self) -> bool:
        return self.running


def _empty_organizer(monkeypatch, events: list[str]) -> StealthOrganizer:
    organizer = object.__new__(StealthOrganizer)
    organizer._quitting = False
    organizer._pending_start = True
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
    # No wait/stop join happens on the interface thread, and shutdown waits
    # for the watcher's finished signal instead of exiting underneath it.
    assert events == ["tray"]

    organizer.thread = None
    organizer._maybe_finish_quit()

    assert events == ["tray", "finish"]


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
