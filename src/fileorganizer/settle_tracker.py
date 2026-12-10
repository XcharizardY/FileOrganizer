"""Require a file's size and mtime to stay unchanged between two scans.

A configured minimum age based only on mtime misses downloads that preserve
an old timestamp (some browsers/copy tools do). This tracker observes each
candidate on one poll and only declares it settled when the next poll sees the
same size and mtime, in addition to the age check.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass

from .ai_sorter import FUTURE_MTIME_TOLERANCE_SECONDS


@dataclass
class _Observation:
    size: int
    mtime_ns: int


class SettleTracker:
    def __init__(
        self,
        min_file_age_seconds: int,
        clock: Callable[[], float] | None = None,
    ):
        self.min_file_age_seconds = max(0, int(min_file_age_seconds))
        self._clock = clock or time.time
        self._observations: dict[str, _Observation] = {}

    @staticmethod
    def key(path: str | os.PathLike) -> str:
        return os.path.normcase(os.path.abspath(os.fspath(path)))

    def is_stable(
        self, path: str | os.PathLike, stat_result: os.stat_result
    ) -> bool:
        now = self._clock()
        # A future timestamp would otherwise bypass every age check and place
        # the file in a future chronological folder.
        if stat_result.st_mtime > now + FUTURE_MTIME_TOLERANCE_SECONDS:
            return False
        if self.min_file_age_seconds <= 0:
            return True

        age = now - stat_result.st_mtime
        if age < self.min_file_age_seconds:
            self._observations[self.key(path)] = _Observation(
                stat_result.st_size, stat_result.st_mtime_ns
            )
            return False

        key = self.key(path)
        previous = self._observations.get(key)
        if previous is None:
            self._observations[key] = _Observation(
                stat_result.st_size, stat_result.st_mtime_ns
            )
            return False

        if (
            previous.size != stat_result.st_size
            or previous.mtime_ns != stat_result.st_mtime_ns
        ):
            self._observations[key] = _Observation(
                stat_result.st_size, stat_result.st_mtime_ns
            )
            return False

        return True

    def prune_missing(self) -> int:
        missing = [
            key for key in self._observations if not os.path.isfile(key)
        ]
        for key in missing:
            self._observations.pop(key, None)
        return len(missing)
