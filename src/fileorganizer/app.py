"""Tray application lifecycle and the background sorting thread."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QApplication,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
    QWidget,
)

from . import config_store
from .ai_sorter import sort_folder
from .app_paths import backups_dir
from .background_watcher import BackgroundWatcher
from .config_store import AppConfig, consume_load_warning
from .dashboard_bridge import DashboardBridge
from .destination_safety import filter_routing_map, filter_watch_folders
from .history import MoveHistory
from .history_dialog import HistoryDialog
from .locations import CONFIG_PATH, HISTORY_PATH, ICON_PATH, TRAY_ICON_PATH
from .logger_setup import LOG_PATH, get_logger
from .ui import PreviewDialog, SettingsWindow, load_icon

logger = get_logger()

MoveRecord = dict[str, Any]


class PreviewThread(QThread):
    """Build a dry-run preview without blocking the interface thread.

    Network folders can take seconds to enumerate. The worker also collects
    every existing file in the newly watched folders, because "only organize
    new files" must exclude files that the sorter itself would skip (young,
    hidden, or ignored files) as well.
    """

    preview_ready = pyqtSignal(object, object, object)
    preview_failed = pyqtSignal(str)

    def __init__(
        self,
        config: AppConfig,
        unseen_folders: list[str],
        history: MoveHistory,
    ) -> None:
        super().__init__()
        self.config = config
        self.unseen_folders = unseen_folders
        self.history = history
        self.failure_message: str | None = None

    def run(self) -> None:
        try:
            routing_map, _problems = filter_routing_map(self.config.routing_map)
            safe_folders, _watch_problems = filter_watch_folders(
                self.unseen_folders, routing_map
            )
            available: list[str] = []
            planned: list[dict[str, Any]] = []
            existing: list[tuple[str, int, int]] = []
            destinations: set[Path] = set()
            errors: list[BaseException] = []

            def record_error(_path: Path, error: BaseException) -> None:
                errors.append(error)

            for folder in safe_folders:
                if self.isInterruptionRequested():
                    return
                errors.clear()
                actions = sort_folder(
                    folder,
                    use_chronological=self.config.use_chronological,
                    routing_map=routing_map,
                    extension_map=self.config.extension_map,
                    sort_by_extension=self.config.sort_by_extension,
                    active_projects=[],
                    duplicate_policy=self.config.duplicate_policy,
                    ignore_patterns=self.config.ignore_patterns,
                    ignore_hidden=self.config.ignore_hidden,
                    skip_cloud_only=self.config.skip_cloud_only,
                    should_attempt=lambda path: not self.history.is_excluded(path),
                    # A dry run is safe to preview immediately; postponing
                    # young files here would hide them from the first-scan
                    # choice and let them move later without consent.
                    min_file_age_seconds=0,
                    dry_run=True,
                    preview_destinations=destinations,
                    should_stop=self.isInterruptionRequested,
                    on_folder_error=record_error,
                    on_error=record_error,
                )
                if errors:
                    logger.warning("Preview deferred for '%s': %s", folder, errors[0])
                    continue

                # Only offer a decision for folders we can enumerate in full.
                # Otherwise "Only Organize New Files" could miss existing files.
                signatures: list[tuple[str, int, int]] = []
                try:
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            if self.isInterruptionRequested():
                                return
                            if entry.is_file(follow_symlinks=False):
                                stat_result = entry.stat(follow_symlinks=False)
                                signatures.append(
                                    (entry.path, stat_result.st_size, stat_result.st_mtime_ns)
                                )
                except OSError as error:
                    logger.warning("Preview deferred for '%s': %s", folder, error)
                    continue

                available.append(folder)
                planned.extend(actions)
                destinations.update(Path(action["dest_path"]) for action in actions)
                existing.extend(signatures)
            if not self.isInterruptionRequested():
                self.preview_ready.emit(planned, available, existing)
        except Exception as error:  # noqa: BLE001
            logger.error(f"Could not build the first-scan preview: {error}")
            if not self.isInterruptionRequested():
                self.failure_message = str(error)
                self.preview_failed.emit(str(error))
        finally:
            self.history.close_thread_connection()


class WatcherThread(QThread):
    # Emitted once per scan with the number of files moved and a short
    # sample of their names. Qt signals are thread-safe to emit from any
    # thread; connect() in the GUI thread handles the marshal.
    files_organized = pyqtSignal(int, str)
    status_changed = pyqtSignal(int, int, str, str)
    dashboard_rows_lost = pyqtSignal(int, str, str)

    def __init__(
        self,
        config: AppConfig,
        history: MoveHistory | None = None,
    ) -> None:
        super().__init__()
        self.watcher = BackgroundWatcher(
            config,
            history=history,
            on_files_organized=self._emit_batch,
            on_status=self.status_changed.emit,
            on_dashboard_lost=self.dashboard_rows_lost.emit,
        )
        self.invalid_destinations = self.watcher.invalid_destinations
        self.invalid_watch_folders = self.watcher.invalid_watch_folders

    def _emit_batch(self, moved_files: list[MoveRecord]) -> None:
        count = len(moved_files)
        names = [
            data.get("filename", "")
            for data in moved_files
            if data.get("filename")
        ]
        sample = ", ".join(names[:3])
        if count > 3:
            sample = f"{sample}, +{count - 3} more"
        self.files_organized.emit(count, sample)

    def run(self) -> None:
        try:
            self.watcher.start_watching()
        finally:
            if self.watcher.history is not None:
                self.watcher.history.close_thread_connection()

    def retry_now(self) -> None:
        self.watcher.retry_now()

    def request_stop(self) -> None:
        """Ask the sort scan to stop without waiting on the GUI thread."""
        self.watcher.stop()
        self.quit()

    def stop(self, timeout_ms: int = 5000) -> bool:
        self.request_stop()
        return self.wait(timeout_ms)


class FileOrganizerApp:
    def __init__(self, app: QApplication | None = None) -> None:
        if app is not None:
            self.app = app
        else:
            instance = QApplication.instance()
            self.app = (
                instance
                if isinstance(instance, QApplication)
                else QApplication(sys.argv)
            )
        self.app.setApplicationName("FileOrganizer")
        self.app.setApplicationDisplayName("FileOrganizer")
        self.app.setQuitOnLastWindowClosed(False)

        self.app.setWindowIcon(load_icon(ICON_PATH))

        self.thread: WatcherThread | None = None
        self.preview_thread: PreviewThread | None = None
        self.preview_required = False
        self._pending_start = False
        self._quitting = False
        self._force_quit_timer: QTimer | None = None
        self._preview_failure = ""
        self._preview_result_pending = False
        self.waiting_count = 0
        self.failed_count = 0
        self.dashboard_lost_count = 0
        self.dashboard_error = ""
        self._dashboard_losses_this_run = 0
        self.last_error = ""
        self.missing_folders: list[str] = []
        self.invalid_destination_count = 0
        self.invalid_watch_folder_count = 0
        self._history_warning_shown = False
        # QDialog/QMessageBox require a QWidget parent. This hidden widget is
        # used for dialogs opened from the tray; passing the FileOrganizerApp
        # object itself raises TypeError and killed the windowed build.
        self.ui_parent = QWidget()
        self.ui_parent.setWindowFlag(Qt.WindowType.Tool)
        self.config = self.load_config()
        self.is_paused = bool(self.config.paused)
        config_warning = consume_load_warning()
        self.history = MoveHistory(HISTORY_PATH)
        self.dashboard_lost_count = self.history.dashboard_lost_count()
        logger.info("FileOrganizer starting up")

        self.init_tray()
        if config_warning:
            self.tray.showMessage(
                "Settings Reset",
                config_warning,
                QSystemTrayIcon.MessageIcon.Warning,
                8000,
            )
        if self.dashboard_lost_count:
            noun = "entry" if self.dashboard_lost_count == 1 else "entries"
            self.tray.showMessage(
                "Dashboard Entries Lost",
                f"{self.dashboard_lost_count} dashboard {noun} could not be "
                "created. The files were still organized; open Move History "
                "to review them.",
                QSystemTrayIcon.MessageIcon.Warning,
                10000,
            )

        if self.config.watch_folders:
            if self.is_paused:
                self.update_tray_state()
            else:
                self.start_watching()
        else:
            self.open_settings()

    def load_config(self) -> AppConfig:
        return config_store.load_config(CONFIG_PATH)

    def save_config(self, config: AppConfig) -> None:
        config_store.save_config(CONFIG_PATH, config)

    def init_tray(self) -> None:
        self.tray = QSystemTrayIcon()
        self.tray.setIcon(load_icon(TRAY_ICON_PATH, ICON_PATH))

        self.menu = QMenu()
        self.status_action = QAction("Idle")
        self.status_action.setEnabled(False)
        self.menu.addAction(self.status_action)
        self.menu.addSeparator()

        self.pause_action = QAction("Pause Watching")
        self.pause_action.triggered.connect(self.toggle_pause)
        self.menu.addAction(self.pause_action)

        self.scan_action = QAction("Scan Now")
        self.scan_action.triggered.connect(self.scan_now)
        self.menu.addAction(self.scan_action)
        self.menu.addSeparator()

        self.history_action = QAction("Move History...")
        self.history_action.triggered.connect(self.open_history)
        self.menu.addAction(self.history_action)

        self.settings_action = QAction("Settings")
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        self.logs_action = QAction("Open Logs")
        self.logs_action.triggered.connect(self.open_logs)
        self.menu.addAction(self.logs_action)

        self.backups_action = QAction("Open Backups Folder")
        self.backups_action.triggered.connect(self.open_backups)
        self.menu.addAction(self.backups_action)
        self.menu.addSeparator()

        self.quit_action = QAction("Quit Organizer")
        self.quit_action.triggered.connect(self.quit_app)
        self.menu.addAction(self.quit_action)

        self.tray.setContextMenu(self.menu)
        self.update_tray_state()
        self.tray.show()

    def update_tray_state(self) -> None:
        if self._quitting:
            self.status_action.setText("Stopping...")
            self.tray.setToolTip(
                "FileOrganizer\nFinishing the current move, then "
                "shutting down."
            )
            self.pause_action.setEnabled(False)
            self.scan_action.setEnabled(False)
            self.history_action.setEnabled(False)
            self.settings_action.setEnabled(False)
            return

        folder_count = len(self.config.watch_folders)
        noun = "folder" if folder_count == 1 else "folders"
        history_failed = bool(
            self.thread and self.thread.watcher.history_failed
        )
        engine_failed = bool(
            self.thread and self.thread.watcher.engine_failed
        )

        if folder_count and self.is_paused:
            self.status_action.setText("Paused")
            tooltip = "FileOrganizer (Paused)"
            if self.dashboard_lost_count:
                noun = (
                    "entry" if self.dashboard_lost_count == 1 else "entries"
                )
                tooltip += (
                    f"\n{self.dashboard_lost_count} dashboard {noun} were "
                    "dropped; the files are still organized. See the log."
                )
            self.tray.setToolTip(tooltip)
            self.pause_action.setText("Resume Watching")
            self.pause_action.setEnabled(True)
            self.scan_action.setEnabled(False)
            return

        if folder_count and self.preview_required:
            pending = self._unseen_folders()
            status = "Preview needed"
            if self.thread is not None:
                status += f" - watching {folder_count - len(pending)}"
            tooltip = (
                "FileOrganizer\nChoose Scan Now to retry the preview, "
                "or check the folders in Settings.\n" + "\n".join(pending[:3])
            )
            if self.missing_folders:
                status += f" - {len(self.missing_folders)} unavailable"
                tooltip += "\nUnavailable: " + ", ".join(
                    self.missing_folders[:3]
                )
            self.status_action.setText(status)
            self.tray.setToolTip(tooltip)
            self.pause_action.setText("Pause Watching")
            self.pause_action.setEnabled(True)
            self.scan_action.setEnabled(True)
            return

        if folder_count and self.preview_thread is not None:
            self.status_action.setText("Preparing preview...")
            self.tray.setToolTip(
                "FileOrganizer\nScanning the new watch folder "
                "without moving anything."
            )
            self.pause_action.setText("Pause Watching")
            self.pause_action.setEnabled(False)
            self.scan_action.setEnabled(False)
            return

        if folder_count:
            status = f"Watching {folder_count} {noun}"
            tooltip = f"FileOrganizer Active\nWatching {folder_count} {noun}"

            if self.missing_folders:
                status += f" - {len(self.missing_folders)} unavailable"
                tooltip += (
                    "\nUnavailable: "
                    + ", ".join(self.missing_folders[:3])
                )
            if self.waiting_count:
                waiting_noun = "file" if self.waiting_count == 1 else "files"
                status += f" - {self.waiting_count} waiting"
                tooltip += (
                    f"\nWaiting on {self.waiting_count} {waiting_noun}"
                )
            if self.failed_count:
                failed_noun = "file" if self.failed_count == 1 else "files"
                status += f" - {self.failed_count} failed"
                tooltip += (
                    f"\n{failed_noun.capitalize()} that could not be moved: "
                    f"{self.failed_count} (use Scan Now to retry)"
                )
            if self.invalid_watch_folder_count:
                status += (
                    f" - {self.invalid_watch_folder_count} unsafe "
                    "watch folder(s) ignored"
                )
                tooltip += (
                    "\nSome watch folders were rejected as unsafe; open "
                    "Settings to fix them."
                )
            if self.invalid_destination_count:
                status += (
                    f" - {self.invalid_destination_count} unsafe "
                    "destination(s) ignored"
                )
                tooltip += (
                    "\nSome destinations were rejected as unsafe; open "
                    "Settings to fix them."
                )
            if history_failed:
                status = "Paused - move history error"
                tooltip += (
                    "\nSorting is paused because the move history could not "
                    "be written. Use Scan Now after fixing the database."
                )
            if engine_failed:
                status = "Paused - sorting engine error"
                tooltip += (
                    "\nSorting is paused after an internal sorter error. "
                    "Use Scan Now to retry."
                )
            if self.dashboard_lost_count:
                noun = "entry" if self.dashboard_lost_count == 1 else "entries"
                status += f" - {self.dashboard_lost_count} dashboard lost"
                tooltip += (
                    f"\n{self.dashboard_lost_count} dashboard {noun} were "
                    "dropped after repeated failures. The files are still in "
                    "their destinations; check the dashboard path and "
                    "connection, then review Move History."
                )
            if self.last_error:
                tooltip += f"\nLast error: {self.last_error[:160]}"
            self.status_action.setText(status)
            self.tray.setToolTip(tooltip)
            self.pause_action.setText("Pause Watching")
            self.pause_action.setEnabled(True)
            self.scan_action.setEnabled(True)
            return

        self.status_action.setText("Idle - no watched folders")
        self.tray.setToolTip("FileOrganizer (Idle)")
        self.pause_action.setText("Pause Watching")
        self.pause_action.setEnabled(False)
        self.scan_action.setEnabled(False)

    def _persist_paused(self, paused: bool) -> None:
        self.config = replace(self.config, paused=paused)
        try:
            self.save_config(self.config)
        except (OSError, TypeError, ValueError) as error:
            logger.error(f"Failed to save pause state: {error}")

    def open_settings(self) -> None:
        was_paused = self.is_paused
        dialog = SettingsWindow(self.config, self.ui_parent)
        if not dialog.exec():
            return

        self.config = dialog.config
        if was_paused:
            self.config = replace(self.config, paused=True)
        else:
            self.config = replace(self.config, paused=False)

        try:
            self.save_config(self.config)
        except (OSError, TypeError, ValueError) as e:
            logger.error(f"Failed to save config '{CONFIG_PATH}': {e}")
            QMessageBox.warning(
                self.ui_parent,
                "Could Not Save Settings",
                f"Your settings are active for this session, but couldn't be written to:\n{CONFIG_PATH}\n\nError: {e}",
            )

        if was_paused and self.config.watch_folders:
            self.is_paused = True
            self._pending_start = False
            self._request_thread_stop()
            if self.preview_thread is not None:
                self.preview_thread.requestInterruption()
            self.preview_required = False
            self.update_tray_state()
        elif not self.config.watch_folders:
            self.is_paused = False
            self._pending_start = False
            self._request_thread_stop()
            self.update_tray_state()
        else:
            self.is_paused = False
            self.start_watching()

    def _unseen_folders(self) -> list[str]:
        previewed = set(self.config.previewed_watch_folders)
        return [path for path in self.config.watch_folders if path and path not in previewed]

    def _preview_unseen_folders(self) -> bool:
        """Start a background preview.

        Returns True when there is nothing to preview (the caller may start
        watching), or False when a preview worker was started/deferred.
        """
        if self.preview_thread is not None:
            if self.preview_thread.isRunning():
                self._pending_start = True
                return False
            # The worker has finished, but its queued finished signal has not
            # been handled yet. Join it before dropping the reference so Qt
            # never destroys a QThread while its OS thread is alive.
            self.preview_thread.wait()
            self.preview_thread = None
        unseen = self._unseen_folders()
        if not unseen:
            self.preview_required = False
            return True

        self.preview_required = False
        self._preview_failure = ""
        self._preview_result_pending = False
        self.preview_thread = PreviewThread(self.config, unseen, self.history)
        self.preview_thread.preview_ready.connect(self._show_preview)
        self.preview_thread.preview_failed.connect(self._preview_failed)
        self.preview_thread.finished.connect(self._preview_finished)
        self.preview_thread.start()
        return False

    def _preview_finished(self) -> None:
        thread = self.preview_thread
        if thread is not None and thread.isRunning():
            return
        if thread is not None:
            thread.wait()
        # A result or failure signal may still be waiting for the event loop.
        # In that case the corresponding slot owns the restart decision; do
        # not clear the thread or start a second preview underneath it.
        if self._preview_result_pending:
            return
        thread_failure = (
            thread.failure_message
            if thread is not None
            else ""
        )
        self.preview_thread = None
        failure = self._preview_failure or thread_failure or ""
        self._preview_failure = ""
        if self._force_quit_timer is not None:
            self._force_quit_timer.stop()
            self._force_quit_timer = None
        if self._quitting:
            self._maybe_finish_quit()
        elif self.is_paused:
            self._pending_start = False
            self.update_tray_state()
        elif failure:
            # Do not retry automatically: a deterministic failure would loop
            # forever. The tray keeps asking for Scan Now or Settings.
            self._pending_start = False
            self.preview_required = True
            self.update_tray_state()
        # "Preview needed" is a status, not a request to retry. A cancelled
        # dialog or an offline drive must wait for an explicit restart.
        elif self._pending_start:
            self._pending_start = False
            self.start_watching()
        else:
            self.update_tray_state()

    def _preview_failed(self, message: str) -> None:
        self._preview_failure = message
        self.preview_required = True
        self.update_tray_state()
        self.tray.showMessage(
            "Preview Failed",
            f"The first-scan preview could not be created:\n{message}",
            QSystemTrayIcon.MessageIcon.Warning,
            6000,
        )

    def _show_preview(
        self,
        planned: list[MoveRecord],
        available: list[str],
        existing: list[tuple[str, int, int]],
    ) -> None:
        self._preview_result_pending = True
        try:
            if self._quitting:
                return
            if self.is_paused:
                self.preview_required = bool(available)
                self.update_tray_state()
                return

            if self.preview_thread is not None and self.preview_thread.config != self.config:
                self._pending_start = True
                return
            self._pending_start = False
            if not available:
                self.preview_required = True
                self.start_watching()
                return

            choice = "organize"
            if planned or existing:
                dialog = PreviewDialog(planned, self.ui_parent)
                dialog.exec()
                choice = dialog.choice

            if choice == "cancel":
                self.preview_required = True
                self.update_tray_state()
                self.tray.showMessage(
                    "Preview Cancelled",
                    "No files were moved. Choose Scan Now or Resume Watching "
                    "when you are ready to decide.",
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )
                return

            if choice == "leave":
                if not self.history.exclude_signatures(existing):
                    self.preview_required = True
                    self.update_tray_state()
                    self.tray.showMessage(
                        "Could Not Save Preview Choice",
                        "The existing files could not be added to the exclusion "
                        "list, so watching was not started. Open Logs for details.",
                        QSystemTrayIcon.MessageIcon.Warning,
                        6000,
                    )
                    return
                logger.info(
                    f"Left {len(existing)} existing file(s) in newly watched "
                    "folder(s) untouched"
                )

            self.config = replace(
                self.config,
                previewed_watch_folders=list(
                    dict.fromkeys(
                        self.config.previewed_watch_folders + available
                    )
                ),
            )
            try:
                self.save_config(self.config)
            except (OSError, TypeError, ValueError) as e:
                logger.error(f"Failed to save preview state: {e}")

            self.preview_required = bool(self._unseen_folders())
            self._preview_failure = ""
            self.start_watching()
        finally:
            self._preview_result_pending = False
            # QDialog.exec() can deliver finished while the dialog is open.
            if self.preview_thread is not None and not self.preview_thread.isRunning():
                self._preview_finished()

    def start_watching(self) -> None:
        if self._quitting or self.is_paused:
            self.update_tray_state()
            return

        if self.thread is not None:
            # A previous scan may still be finishing a network operation.
            # Ask it to stop and start only after its finished signal.
            self._pending_start = True
            self.thread.request_stop()
            self.update_tray_state()
            return

        self.waiting_count = 0
        self.failed_count = 0
        self.last_error = ""
        self.invalid_destination_count = 0
        self.invalid_watch_folder_count = 0
        self._history_warning_shown = False

        if not self.config.watch_folders:
            self.update_tray_state()
            return

        if not self._preview_result_pending and not self._preview_unseen_folders():
            self.update_tray_state()
            return

        # A preview may cover only part of the watch list. Start that subset
        # without immediately launching another preview for the rest.
        approved = set(self.config.previewed_watch_folders)
        ready = [path for path in self.config.watch_folders if path in approved]
        if not ready:
            self.update_tray_state()
            return
        self.thread = WatcherThread(replace(self.config, watch_folders=ready), self.history)
        self.thread.files_organized.connect(self.show_organize_summary)
        self.thread.status_changed.connect(self.update_health)
        self.thread.dashboard_rows_lost.connect(self._dashboard_rows_lost)
        self.thread.finished.connect(
            lambda thread=self.thread: self._watcher_finished(thread)
        )
        self.thread.start()
        self.invalid_destination_count = len(self.thread.invalid_destinations)
        self.invalid_watch_folder_count = len(self.thread.invalid_watch_folders)
        self.update_tray_state()

        if self.thread.invalid_watch_folders or self.thread.invalid_destinations:
            problems = (
                self.thread.invalid_watch_folders
                + self.thread.invalid_destinations
            )
            details = "\n".join(problems[:3])
            remaining = len(problems) - 3
            if remaining > 0:
                details += f"\nand {remaining} more"
            title = (
                "Unsafe Folders Ignored"
                if self.thread.invalid_watch_folders
                else "Unsafe Destinations Ignored"
            )
            self.tray.showMessage(
                title,
                f"{details}\nOpen Settings to fix them.",
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )
            return

        count = len(ready)
        noun = "folder" if count == 1 else "folders"
        self.tray.showMessage(
            "FileOrganizer Active",
            f"Quietly organizing {count} {noun}",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def _request_thread_stop(self) -> None:
        if self.thread is not None:
            self.thread.request_stop()

    def _watcher_finished(self, thread: WatcherThread) -> None:
        if thread is not self.thread:
            return
        thread.wait()
        self.thread = None
        if self._force_quit_timer is not None:
            self._force_quit_timer.stop()
            self._force_quit_timer = None
        if self._quitting:
            self._maybe_finish_quit()
            return
        if self._pending_start and not self.is_paused:
            self._pending_start = False
            self.start_watching()
        else:
            self._pending_start = False
            self.update_tray_state()

    def toggle_pause(self) -> None:
        if self.is_paused:
            self.resume_watching()
        else:
            self.pause_watching()

    def pause_watching(self) -> None:
        if not self.config.watch_folders:
            return
        self.is_paused = True
        self._pending_start = False
        self._persist_paused(True)
        self._request_thread_stop()
        if self.preview_thread is not None:
            self.preview_thread.requestInterruption()
            self.preview_required = True
        self.waiting_count = 0
        self.last_error = ""
        self.update_tray_state()
        self.tray.showMessage(
            "FileOrganizer",
            "Watching paused. Files will stay where they are.",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def resume_watching(self) -> None:
        if not self.is_paused:
            return
        self.is_paused = False
        self._persist_paused(False)
        self.start_watching()

    def scan_now(self) -> None:
        if self.is_paused or not self.config.watch_folders:
            return
        if self.thread is not None and not self.preview_required:
            self.thread.retry_now()
            self.tray.showMessage(
                "FileOrganizer",
                "Scanning watched folders now.",
                QSystemTrayIcon.MessageIcon.Information,
                1500,
            )
            return
        self.start_watching()

    def open_history(self) -> None:
        HistoryDialog(
            self.history,
            self.ui_parent,
            on_undone=self._handle_undone,
        ).exec()

    def _handle_undone(self, record: MoveRecord) -> None:
        """Update the dashboard from the undo worker, never the GUI thread."""
        if not self.config.dashboard_db_path:
            return
        try:
            row_id = record.get("dashboard_row_id")
            DashboardBridge(self.config.dashboard_db_path).mark_restored(
                record.get("dest_path", ""),
                record.get("source_path", ""),
                row_id=int(row_id) if row_id is not None else None,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not update the dashboard after undo: {e}")

    def open_logs(self) -> None:
        if not os.path.exists(LOG_PATH):
            self.tray.showMessage(
                "FileOrganizer",
                "No log entries have been written yet.",
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )
            return
        try:
            os.startfile(LOG_PATH)
        except OSError as e:
            self.tray.showMessage(
                "FileOrganizer",
                f"Could not open the log file:\n{e}",
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    def open_backups(self) -> None:
        folder = backups_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError as e:
            self.tray.showMessage(
                "FileOrganizer",
                f"Could not open the backups folder:\n{e}",
                QSystemTrayIcon.MessageIcon.Warning,
                4000,
            )

    def show_organize_summary(self, count: int, sample: str) -> None:
        if count <= 0:
            return
        noun = "file" if count == 1 else "files"
        message = f"Moved {count} {noun}"
        if sample:
            message += f"\n{sample}"
        self.tray.showMessage(
            "FileOrganizer",
            message,
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    def _dashboard_rows_lost(self, total: int, reason: str, error: str) -> None:
        # The watcher reports a cumulative count for its own lifetime; this app
        # may already include losses loaded from the history database.
        self.dashboard_lost_count += 1
        self._dashboard_losses_this_run += 1
        self.dashboard_error = error or "unknown dashboard error"
        self.update_tray_state()
        if (
            self._dashboard_losses_this_run == 1
            or self._dashboard_losses_this_run % 25 == 0
        ):
            noun = "entry" if self.dashboard_lost_count == 1 else "entries"
            self.tray.showMessage(
                "Dashboard Entries Lost",
                f"{self.dashboard_lost_count} dashboard {noun} could not be "
                f"created ({reason}).\n"
                "The files were still organized; open Move History to review "
                f"them.\nLast error: {self.dashboard_error[:180]}",
                QSystemTrayIcon.MessageIcon.Warning,
                10000,
            )

    def update_health(
        self,
        waiting: int,
        failed: int,
        last_error: str,
        missing: str = "",
    ) -> None:
        self.waiting_count = max(0, int(waiting))
        self.failed_count = max(0, int(failed))
        self.last_error = last_error or ""
        if missing:
            self.missing_folders = [
                line for line in missing.splitlines() if line
            ]
        else:
            self.missing_folders = []
        if (
            self.thread
            and self.thread.watcher.history_failed
            and not self._history_warning_shown
        ):
            self._history_warning_shown = True
            self.tray.showMessage(
                "Sorting Paused",
                self.thread.watcher.history_error
                or "Move history could not be written.",
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )
        self.update_tray_state()

    def quit_app(self) -> None:
        if self._quitting:
            return
        logger.info("FileOrganizer shutting down")
        self._quitting = True
        self._pending_start = False
        if self.preview_thread is not None:
            self.preview_thread.requestInterruption()
        if self.thread is not None:
            # Never wait on the GUI thread. A move on a slow network share can
            # take a long time; the tray shows "Stopping..." and the app exits
            # as soon as the current file finishes.
            self.thread.request_stop()
        self.update_tray_state()
        self._maybe_finish_quit()
        if self._quitting and (self.thread is not None or self.preview_thread is not None):
            self._force_quit_timer = QTimer()
            self._force_quit_timer.setSingleShot(True)
            self._force_quit_timer.timeout.connect(self._offer_force_quit)
            self._force_quit_timer.start(30000)

    def _offer_force_quit(self) -> None:
        if not self._quitting or (self.thread is None and self.preview_thread is None):
            return
        answer = QMessageBox.question(
            self.ui_parent,
            "Still stopping",
            "A file operation is still blocked. Force quit now? An in-progress "
            "move may be incomplete; use this only if the app remains stuck.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            # os._exit skips Qt's cleanup, which leaves a ghost tray icon until
            # Explorer redraws it. Remove the icon before leaving.
            self.tray.hide()
            self.tray.setVisible(False)
            self.app.processEvents()
            os._exit(1)
        self._force_quit_timer = QTimer()
        self._force_quit_timer.setSingleShot(True)
        self._force_quit_timer.timeout.connect(self._offer_force_quit)
        self._force_quit_timer.start(30000)

    def _maybe_finish_quit(self) -> None:
        if not self._quitting:
            return
        preview = self.preview_thread
        if preview is not None and preview.isRunning():
            return
        if self.thread is not None:
            return
        self._finish_quit()

    def _finish_quit(self) -> None:
        self.history.close()
        self.tray.hide()
        self.app.quit()
