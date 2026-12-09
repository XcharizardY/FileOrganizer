"""Background polling loop that organizes all watched folders."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from .ai_sorter import SortingAborted, sort_folder
from .destination_safety import filter_routing_map, filter_watch_folders
from .logger_setup import get_logger
from .retry_tracker import RetryTracker
from .settle_tracker import SettleTracker

logger = get_logger()

try:
    from .dashboard_bridge import DashboardBridge
except ImportError:  # pragma: no cover - packaging fallback
    DashboardBridge = None  # type: ignore[assignment,misc]

POLL_INTERVAL_SECONDS = 5
DASHBOARD_RETRY_SECONDS = 30.0


class BackgroundWatcher:
    def __init__(
        self,
        config,
        history=None,
        on_files_organized=None,
        on_status=None,
    ) -> None:
        self.config = config
        self.history = history
        # Callback(list[dict]) - called once per scan with every file moved
        # during that scan. Called from THIS background thread, so receivers
        # (app.py) must marshal it back to the GUI thread, e.g. via a
        # pyqtSignal. Never touch QSystemTrayIcon directly from here.
        self.on_files_organized = on_files_organized
        # Callback(waiting, failed, last_error, unavailable_folders) - health.
        self.on_status = on_status
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self.routing_map, self.invalid_destinations = filter_routing_map(
            config.routing_map
        )
        for problem in self.invalid_destinations:
            logger.warning(f"Ignoring unsafe destination: {problem}")

        self.watch_folders, self.invalid_watch_folders = filter_watch_folders(
            config.watch_folders, self.routing_map
        )
        for problem in self.invalid_watch_folders:
            logger.warning(f"Ignoring unsafe watch folder: {problem}")

        self.retry_tracker = RetryTracker()
        self.settle_tracker = SettleTracker(config.min_file_age_seconds)

        # The dashboard bridge is created lazily on the worker thread. Making
        # SQLite open a possibly-locked OneDrive database in the GUI thread
        # could freeze the tray during startup. A missing database is retried
        # periodically so a dashboard installed/started later reconnects.
        self.bridge: Any = None
        self._bridge_retry_at = 0.0
        self.folder_errors: dict[str, str] = {}
        self.history_failed = False
        self.history_error = ""

    def _fail_history(self, message: str) -> None:
        self.history_failed = True
        self.history_error = message

    def _ensure_bridge(self) -> None:
        path = self.config.dashboard_db_path
        if not path or DashboardBridge is None:
            return
        if self.bridge is not None:
            if os.path.isfile(path):
                return
            logger.info("Dashboard database disappeared; reconnecting later")
            self.bridge = None
        now = time.monotonic()
        if now < self._bridge_retry_at:
            return
        self._bridge_retry_at = now + DASHBOARD_RETRY_SECONDS
        try:
            self.bridge = DashboardBridge(path)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"Dashboard bridge disabled: {error}")

    def _should_attempt(self, path: str) -> bool:
        if self.history_failed:
            return False
        if not self.retry_tracker.should_attempt(path):
            return False
        if self.history is None:
            return True

        excluded = self.history.is_excluded(path)
        if self.history.last_error:
            self._fail_history(
                "Move history or sort exclusions became unreadable, so "
                "sorting was paused to avoid moves that cannot be undone. "
                f"{self.history.last_error}"
            )
            return False
        return not excluded

    def _handle_before_move(self, file_data: dict[str, Any]) -> None:
        if self.history is None:
            return
        record_id = self.history.begin_move(
            source_path=file_data["source_path"],
            dest_path=file_data["dest_path"],
            base_category=file_data["base_category"],
            file_type=file_data["file_type"],
        )
        if record_id is None:
            message = (
                "The move history could not be written, so sorting was "
                "paused before any file was moved."
            )
            if self.history.last_error:
                message += f" {self.history.last_error}"
            self._fail_history(message)
            raise SortingAborted(message)
        file_data["history_id"] = record_id

    def _handle_move_failed(
        self,
        file_data: dict[str, Any],
        _error: BaseException,
    ) -> None:
        if self.history is None:
            return
        record_id = file_data.get("history_id")
        if record_id is not None:
            self.history.cancel_move(int(record_id))

    def _handle_moved(
        self,
        file_data: dict[str, Any],
        moved_files: list[dict[str, Any]],
    ) -> None:
        moved_files.append(file_data)
        source_path = file_data["source_path"]
        self.retry_tracker.record_success(source_path)
        logger.info(
            f"Moved '{file_data['filename']}' -> {file_data['dest_path']}"
        )

        record_id = file_data.get("history_id")
        if self.history is not None:
            if record_id is not None:
                if not self.history.complete_move(
                    int(record_id),
                    file_data["dest_path"],
                    backup_path=file_data.get("backup_path"),
                ):
                    # The PENDING row already contains both paths, so undo is
                    # still possible. Log the problem without pretending the
                    # move did not happen.
                    logger.error(
                        "Move succeeded but its history row could not be "
                        f"completed: {self.history.last_error}"
                    )
            else:
                self.history.record_move(
                    source_path=source_path,
                    dest_path=file_data["dest_path"],
                    base_category=file_data["base_category"],
                    file_type=file_data["file_type"],
                    backup_path=file_data.get("backup_path"),
                )

        # Only matched documents are logged to the dashboard; unrelated
        # personal files never leak into the shared project database.
        if self.bridge and file_data.get("project_id") is not None:
            dashboard_row_id = self.bridge.log_document(
                project_id=file_data["project_id"],
                client_id=file_data["client_id"],
                file_name=file_data["filename"],
                dest_path=file_data["dest_path"],
                category=file_data["doc_category"],
                file_type=file_data["file_type"],
            )
            if dashboard_row_id is None:
                # The database may have gone away. Stop using this handle and
                # let _ensure_bridge reconnect on a later scan.
                self.bridge = None
                self._bridge_retry_at = time.monotonic() + DASHBOARD_RETRY_SECONDS
            elif self.history is not None and record_id is not None:
                self.history.set_dashboard_row(int(record_id), dashboard_row_id)

    def _handle_error(self, file_path: Path, error: BaseException) -> None:
        from .safe_move import PermanentMoveError

        if self.history is not None:
            self.history.cancel_pending(str(file_path))

        if isinstance(error, PermanentMoveError):
            already_failed = not self.retry_tracker.should_attempt(file_path)
            self.retry_tracker.record_permanent_failure(file_path, error)
            if not already_failed:
                logger.error(
                    f"Permanent move failure for '{Path(file_path).name}': {error}"
                )
            return

        attempts, delay = self.retry_tracker.record_failure(file_path, error)
        name = Path(file_path).name

        # Log the first few attempts and then every fifth one, so a file
        # stuck behind a long-running cloud sync does not fill the log.
        if attempts <= len(self.retry_tracker.delays) or attempts % 5 == 0:
            logger.warning(
                f"Could not organize '{name}' (attempt {attempts}); "
                f"retrying in {delay}s: {error}"
            )
        else:
            logger.debug(
                f"Still waiting on '{name}' (attempt {attempts}): {error}"
            )

    def _record_folder_error(self, folder: Path, error: OSError) -> None:
        self.folder_errors[str(folder)] = str(error)

    @property
    def missing_watch_folders(self) -> list[str]:
        return [
            folder
            for folder in self.watch_folders
            if folder and not Path(folder).is_dir()
        ]

    def _unavailable_folders(self) -> list[str]:
        missing = set(self.missing_watch_folders)
        problems = [f"{folder} (unavailable)" for folder in sorted(missing)]
        for folder, error in sorted(self.folder_errors.items()):
            if folder not in missing:
                problems.append(f"{folder}: {error}")
        return problems

    def _report_status(self) -> None:
        if self.on_status:
            error = self.history_error or self.retry_tracker.last_error()
            try:
                self.on_status(
                    self.retry_tracker.waiting_count(),
                    self.retry_tracker.failed_count(),
                    error,
                    "\n".join(self._unavailable_folders()),
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"Status callback failed: {e}")

    def scan_once(self) -> list[dict[str, Any]]:
        """Scan every watched folder once. Also used by Scan Now and tests."""
        moved_files: list[dict[str, Any]] = []

        if self.history_failed:
            self._report_status()
            return moved_files

        self._ensure_bridge()

        for folder in self.watch_folders:
            if self._stop_event.is_set():
                break
            if not folder or not Path(folder).is_dir():
                continue

            self.folder_errors.pop(folder, None)
            try:
                sort_folder(
                    folder,
                    use_chronological=self.config.use_chronological,
                    routing_map=self.routing_map,
                    extension_map=self.config.extension_map,
                    sort_by_extension=self.config.sort_by_extension,
                    active_projects=(
                        (lambda: self.bridge.get_active_projects())
                        if self.bridge
                        else []
                    ),
                    duplicate_policy=self.config.duplicate_policy,
                    ignore_patterns=self.config.ignore_patterns,
                    ignore_hidden=self.config.ignore_hidden,
                    min_file_age_seconds=self.config.min_file_age_seconds,
                    should_attempt=self._should_attempt,
                    is_stable=self.settle_tracker.is_stable,
                    on_before_move=self._handle_before_move,
                    on_move_failed=self._handle_move_failed,
                    on_moved=lambda file_data: self._handle_moved(
                        file_data, moved_files
                    ),
                    on_error=self._handle_error,
                    on_folder_error=self._record_folder_error,
                    should_stop=self._stop_event.is_set,
                )
            except SortingAborted as error:
                if not self.history_failed:
                    self._fail_history(str(error))
                break
            except Exception as e:  # noqa: BLE001
                logger.error(f"Engine crash in '{folder}': {e}")
                self._fail_history(f"Sorting paused after an engine error: {e}")

            if self.history_failed or self._stop_event.is_set():
                break

        if not self._stop_event.is_set():
            self.retry_tracker.prune_missing()
            self.settle_tracker.prune_missing()
        self._report_status()

        if moved_files and self.on_files_organized:
            try:
                self.on_files_organized(list(moved_files))
            except Exception as e:  # noqa: BLE001
                logger.error(f"Notification callback failed: {e}")

        return moved_files

    def retry_now(self) -> None:
        """Clear backoff cooldowns so the next scan retries immediately."""
        self.history_failed = False
        self.history_error = ""
        self.retry_tracker.reset_cooldowns()
        self._bridge_retry_at = 0.0
        self.wake()

    def start_watching(self) -> None:
        logger.info(
            f"Watcher started - watching {len(self.watch_folders)} "
            f"folder(s): {self.watch_folders}"
        )

        while not self._stop_event.is_set():
            if not self.history_failed:
                self.scan_once()
            else:
                self._report_status()

            # Wake immediately for Scan Now/stop instead of finishing the
            # full poll interval.
            self._wake_event.wait(POLL_INTERVAL_SECONDS)
            self._wake_event.clear()

    def wake(self) -> None:
        """Trigger an immediate scan on the next loop iteration."""
        self._wake_event.set()

    def stop(self) -> None:
        logger.info("Watcher stopped")
        self._stop_event.set()
        self._wake_event.set()
