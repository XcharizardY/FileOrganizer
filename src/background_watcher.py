import threading
from pathlib import Path

from ai_sorter import sort_folder
from logger_setup import get_logger

logger = get_logger()

try:
    from dashboard_bridge import DashboardBridge
except ImportError:
    DashboardBridge = None

POLL_INTERVAL_SECONDS = 5


class BackgroundWatcher:
    def __init__(self, config, history=None, on_file_organized=None):
        self.config = config
        self.history = history
        # Callback(msg: str) - called from THIS background thread, so the
        # receiver (main.py) must marshal it back to the GUI thread, e.g.
        # via a pyqtSignal. Never touch QSystemTrayIcon directly from here.
        self.on_file_organized = on_file_organized
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self.bridge = None
        if config.dashboard_db_path and DashboardBridge:
            try:
                self.bridge = DashboardBridge(config.dashboard_db_path)
            except Exception as e:
                logger.warning(f"Dashboard bridge disabled: {e}")

    def scan_once(self):
        """Scan every watched folder once. Also used by Scan Now and tests."""
        for folder in self.config.watch_folders:
            if not folder or not Path(folder).exists():
                continue

            try:
                active_projects = (
                    self.bridge.get_active_projects() if self.bridge else []
                )
                moved_files = sort_folder(
                    folder,
                    use_chronological=self.config.use_chronological,
                    routing_map=self.config.routing_map,
                    sort_by_extension=self.config.sort_by_extension,
                    active_projects=active_projects,
                    duplicate_policy=self.config.duplicate_policy,
                    ignore_patterns=self.config.ignore_patterns,
                    ignore_hidden=self.config.ignore_hidden,
                    min_file_age_seconds=self.config.min_file_age_seconds,
                )

                for file_data in moved_files:
                    logger.info(
                        f"Moved '{file_data['filename']}' -> "
                        f"{file_data['dest_path']}"
                    )

                    if self.history:
                        self.history.record_move(
                            source_path=file_data["source_path"],
                            dest_path=file_data["dest_path"],
                            base_category=file_data["base_category"],
                            file_type=file_data["file_type"],
                        )

                    if self.bridge:
                        self.bridge.log_document(
                            project_id=file_data["project_id"],
                            client_id=file_data["client_id"],
                            file_name=file_data["filename"],
                            dest_path=file_data["dest_path"],
                            category=file_data["doc_category"],
                            file_type=file_data["file_type"],
                        )

                    if self.on_file_organized:
                        label = file_data["project_name"] or "General"
                        msg = f"{file_data['filename']} → {label}"
                        self.on_file_organized(msg)
            except Exception as e:
                logger.error(f"Engine crash in '{folder}': {e}")

    def start_watching(self):
        logger.info(
            f"Watcher started - watching {len(self.config.watch_folders)} "
            f"folder(s): {self.config.watch_folders}"
        )

        while not self._stop_event.is_set():
            self.scan_once()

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
