"""Track transient move failures and back off before retrying.

A locked or cloud-synced file can fail to move for a short while. Retrying
every poll cycle produces noisy logs and unnecessary I/O, so failures are
kept here with an increasing delay. After a bounded number of attempts the
file is marked failed instead of being retried forever.

The tracker is shared between the watcher thread and the GUI thread (Scan
Now), so every operation is guarded by a lock.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

DEFAULT_RETRY_DELAYS = (5, 15, 60, 300, 900)
DEFAULT_MAX_ATTEMPTS = 8


@dataclass
class RetryEntry:
    attempts: int
    next_attempt: float
    last_error: str
    size: int | None
    mtime_ns: int | None
    failed_at: float
    failed: bool = False


class RetryTracker:
    def __init__(
        self,
        delays: Iterable[int] = DEFAULT_RETRY_DELAYS,
        clock: Callable[[], float] | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ):
        cleaned = tuple(max(1, int(delay)) for delay in delays)
        self._delays = cleaned or DEFAULT_RETRY_DELAYS
        self._clock = clock or time.monotonic
        self._max_attempts = max(1, int(max_attempts))
        self._entries: dict[str, RetryEntry] = {}
        self._lock = threading.RLock()

    @property
    def delays(self) -> tuple[int, ...]:
        return self._delays

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    @staticmethod
    def key(path: str | os.PathLike) -> str:
        return os.path.normcase(os.path.abspath(os.fspath(path)))

    @staticmethod
    def _signature(path: str | os.PathLike) -> tuple[int | None, int | None]:
        try:
            stat_result = os.stat(path)
        except OSError:
            return None, None
        return stat_result.st_size, stat_result.st_mtime_ns

    def should_attempt(self, path: str | os.PathLike) -> bool:
        key = self.key(path)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return True

            size, mtime_ns = self._signature(path)
            if size is not None and (
                size != entry.size or mtime_ns != entry.mtime_ns
            ):
                # The file changed while it was waiting, so it is probably
                # still being written. Give it a fresh attempt immediately,
                # even after the retry limit marked it failed.
                self._entries.pop(key, None)
                return True
            if entry.failed:
                return False

            return self._clock() >= entry.next_attempt

    def record_failure(
        self,
        path: str | os.PathLike,
        error: BaseException | str,
    ) -> tuple[int, int]:
        key = self.key(path)
        now = self._clock()
        with self._lock:
            previous = self._entries.get(key)
            attempts = (previous.attempts if previous else 0) + 1
            delay = self._delays[min(attempts - 1, len(self._delays) - 1)]
            failed = attempts >= self._max_attempts
            size, mtime_ns = self._signature(path)
            self._entries[key] = RetryEntry(
                attempts=attempts,
                next_attempt=float("inf") if failed else now + delay,
                last_error=str(error),
                size=size,
                mtime_ns=mtime_ns,
                failed_at=now,
                failed=failed,
            )
            return attempts, delay

    def record_permanent_failure(
        self,
        path: str | os.PathLike,
        error: BaseException | str,
    ) -> None:
        key = self.key(path)
        now = self._clock()
        with self._lock:
            size, mtime_ns = self._signature(path)
            self._entries[key] = RetryEntry(
                attempts=self._max_attempts,
                next_attempt=float("inf"),
                last_error=str(error),
                size=size,
                mtime_ns=mtime_ns,
                failed_at=now,
                failed=True,
            )

    def record_success(self, path: str | os.PathLike) -> None:
        with self._lock:
            self._entries.pop(self.key(path), None)

    def reset_cooldowns(self) -> None:
        """Make every waiting file eligible for the next scan.

        Manually choosing "Scan Now" also gives previously failed files a
        fresh set of attempts; the user explicitly asked for a retry.
        """
        with self._lock:
            for entry in self._entries.values():
                entry.next_attempt = 0.0
                if entry.failed:
                    entry.failed = False
                    entry.attempts = 0

    def prune_missing(self) -> int:
        with self._lock:
            missing = [key for key in self._entries if not os.path.isfile(key)]
            for key in missing:
                self._entries.pop(key, None)
            return len(missing)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._entries)

    def waiting_count(self) -> int:
        with self._lock:
            return sum(1 for entry in self._entries.values() if not entry.failed)

    def failed_count(self) -> int:
        with self._lock:
            return sum(1 for entry in self._entries.values() if entry.failed)

    def last_error(self) -> str:
        with self._lock:
            if not self._entries:
                return ""
            entry = max(self._entries.values(), key=lambda item: item.failed_at)
            return entry.last_error
