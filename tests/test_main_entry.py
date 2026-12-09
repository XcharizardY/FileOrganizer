"""Entry-point tests for the single-instance guard and Qt startup path."""

from __future__ import annotations

import fileorganizer.main as main


class FakeApplication:
    def __init__(self, argv):
        self.argv = argv
        self.exec_called = False

    def setApplicationName(self, name):
        self.application_name = name

    def setApplicationDisplayName(self, name):
        self.display_name = name

    def setQuitOnLastWindowClosed(self, enabled):
        self.quit_on_last_window_closed = enabled

    def setWindowIcon(self, icon):
        self.window_icon = icon

    def exec(self):
        self.exec_called = True
        return 0


def test_main_starts_the_event_loop_and_releases_the_lock(
    tmp_path, monkeypatch
):
    application = FakeApplication([])
    organizer_calls = []
    messages = []

    monkeypatch.setattr(main, "migrate_legacy_data", lambda root: [])
    monkeypatch.setattr(main, "acquire_instance_mutex", lambda: True)
    monkeypatch.setattr(main, "release_instance_mutex", lambda: None)
    monkeypatch.setattr(main, "QApplication", lambda argv: application)
    monkeypatch.setattr(
        main, "instance_lock_path", lambda: str(tmp_path / "app.lock")
    )
    monkeypatch.setattr(
        main,
        "StealthOrganizer",
        lambda app: organizer_calls.append(app),
    )

    result = main.main()

    assert result == 0
    assert application.exec_called is True
    assert organizer_calls == [application]
    assert not messages


def test_main_exits_when_another_copy_holds_the_mutex(
    tmp_path, monkeypatch
):
    application = FakeApplication([])
    messages = []

    monkeypatch.setattr(main, "migrate_legacy_data", lambda root: [])
    monkeypatch.setattr(main, "acquire_instance_mutex", lambda: False)
    monkeypatch.setattr(main, "QApplication", lambda argv: application)
    monkeypatch.setattr(
        main,
        "QMessageBox",
        type(
            "FakeMessageBox",
            (),
            {
                "information": staticmethod(
                    lambda *args, **kwargs: messages.append(args[2])
                )
            },
        ),
    )

    result = main.main()

    assert result == 1
    assert messages
    assert "already running" in messages[0]
    assert application.exec_called is False
