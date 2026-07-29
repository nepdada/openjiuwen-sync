"""Per-PR locks so dual-lane webhook workers serialize the same MR."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class PerPrLocks:
    """Re-entrant locks keyed by GitCode sync key (``owner/repo#iid``)."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    def _lock_for(self, key: str) -> threading.RLock:
        normalized = str(key or "").strip() or "__empty__"
        with self._guard:
            lock = self._locks.get(normalized)
            if lock is None:
                lock = threading.RLock()
                self._locks[normalized] = lock
            return lock

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        lock = self._lock_for(key)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
