import threading
from pathlib import Path

from ai_sorter import sort_folder
from destination_safety import filter_routing_map
from logger_setup import get_logger
from retry_tracker import RetryTracker
from settle_tracker import SettleTracker

logger = get_logger()

try:
    from dashboard_bridge import DashboardBridge
except ImportError:
    DashboardBridge = None

POLL_INTERVAL_SECONDS = 5


class HistoryWriteError(RuntimeError):
    """The move succeeded but its undo record could not be written."""


class BackgroundWatcher:
    def __init__(
        self,
        config,
        history=None,
        on_files_organized=None,
        on_status=None,
    ):
        self.config = config
        self.history = history
        # Callback(list[dict]) - called once per scan with every file moved
        # during that scan. Called from THIS background thread, so receivers
        # (main.py) must marshal it back to the GUI thread, e.g. via a
        # pyqtSignal. Never touch QSystemTrayIcon directly from here.
        self.on_files_organized = on_files_organized
        # Callback(waiting, failed, last_error, missing_csv) - health updates.
        self.on_status = on_status
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self.routing_map, self.invalid_destinations = filter_routing_map(
            config.routing_map
        )
        for problem in self.invalid_destinations:
            logger.warning(f"Ignoring unsafe destination: {problem}")

        self.retry_tracker = RetryTracker()
        self.settle_tracker = SettleTracker(config.min_file_age_seconds)

        # The dashboard bridge is created lazily on the worker thread. Making
        # SQLite open a possibly-locked OneDrive database in the GUI thread
        # could freeze the tray during startup.
        self.bridge = None
        self._bridge_attempted = False
        self.history_failed = False
        self.history_error = ""

    def _ensure_bridge(self):
        if self._bridge_attempted or not self.config.dashboard_db_path:
            return
        self._bridge_attempted = True
        if not DashboardBridge:
            return
        try:
            self.bridge = DashboardBridge(self.config.dashboard_db_path)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Dashboard bridge disabled: {e}")

    def _should_attempt(self, path):
        if self.history_failed:
            return False
        if not self.retry_tracker.should_attempt(path):
            return False
        return not (
            self.history is not None and self.history.is_excluded(path)
        )

    def _handle_moved(self, file_data, moved_files):
        moved_files.append(file_data)
        self.retry_tracker.record_success(file_data["source_path"])
        logger.info(
            f"Moved '{file_data['filename']}' -> {file_data['dest_path']}"
        )

        if self.history:
            record_id = self.history.record_move(
                source_path=file_data["source_path"],
                dest_path=file_data["dest_path"],
                base_category=file_data["base_category"],
                file_type=file_data["file_type"],
                backup_path=file_data.get("backup_path"),
            )
            if record_id is None:
                self.history_failed = True
                self.history_error = (
                    "The move history could not be written, so sorting was "
                    "paused to avoid moves that cannot be undone."
                )
                raise HistoryWriteError(self.history_error)

        # Only matched documents are logged to the dashboard; unrelated
        # personal files never leak into the shared project database.
        if self.bridge and file_data.get("project_id") is not None:
            self.bridge.log_document(
                project_id=file_data["project_id"],
                client_id=file_data["client_id"],
                file_name=file_data["filename"],
                dest_path=file_data["dest_path"],
                category=file_data["doc_category"],
                file_type=file_data["file_type"],
            )

    def _handle_error(self, file_path, error):
        from safe_move import PermanentMoveError

        if isinstance(error, PermanentMoveError):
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

    @property
    def missing_watch_folders(self):
        return [
            folder
            for folder in self.config.watch_folders
            if folder and not Path(folder).is_dir()
        ]

    def _report_status(self):
        if self.on_status:
            missing = self.missing_watch_folders
            error = self.history_error or self.retry_tracker.last_error()
            try:
                self.on_status(
                    self.retry_tracker.waiting_count(),
                    self.retry_tracker.failed_count(),
                    error,
                    "\n".join(missing),
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"Status callback failed: {e}")

    def scan_once(self):
        """Scan every watched folder once. Also used by Scan Now and tests."""
        moved_files = []

        if self.history_failed:
            self._report_status()
            return moved_files

        self._ensure_bridge()

        for folder in self.config.watch_folders:
            if not folder or not Path(folder).is_dir():
                continue

            try:
                sort_folder(
                    folder,
                    use_chronological=self.config.use_chronological,
                    routing_map=self.routing_map,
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
                    on_moved=lambda file_data: self._handle_moved(
                        file_data, moved_files
                    ),
                    on_error=self._handle_error,
                )
            except Exception as e:  # noqa: BLE001
                logger.error(f"Engine crash in '{folder}': {e}")
                self.history_failed = True
                self.history_error = f"Sorting paused after an engine error: {e}"

            if self.history_failed:
                break

        self.retry_tracker.prune_missing()
        self.settle_tracker.prune_missing()
        self._report_status()

        if moved_files and self.on_files_organized:
            try:
                self.on_files_organized(list(moved_files))
            except Exception as e:  # noqa: BLE001
                logger.error(f"Notification callback failed: {e}")

        return moved_files

    def retry_now(self):
        """Clear backoff cooldowns so the next scan retries immediately."""
        self.history_failed = False
        self.history_error = ""
        self.retry_tracker.reset_cooldowns()
        self.wake()

    def start_watching(self):
        logger.info(
            f"Watcher started - watching {len(self.config.watch_folders)} "
            f"folder(s): {self.config.watch_folders}"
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

    def wake(self):
        """Trigger an immediate scan on the next loop iteration."""
        self._wake_event.set()

    def stop(self):
        logger.info("Watcher stopped")
        self._stop_event.set()
        self._wake_event.set()
