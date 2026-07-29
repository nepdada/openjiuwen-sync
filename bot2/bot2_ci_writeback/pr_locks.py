"""Per-PR locks so dual-lane webhook workers serialize the same MR."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class _LockEntry:
    lock: threading.RLock = field(default_factory=threading.RLock)
    waiters: int = 0


class PerPrLocks:
    """Re-entrant locks keyed by GitCode sync key (``owner/repo#iid``).

    Idle entries are removed when the last waiter releases so the map cannot
    grow without bound across many historical MRs.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, _LockEntry] = {}

    def __len__(self) -> int:
        with self._guard:
            return len(self._locks)

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        normalized = str(key or "").strip() or "__empty__"
        with self._guard:
            entry = self._locks.get(normalized)
            if entry is None:
                entry = _LockEntry()
                self._locks[normalized] = entry
            entry.waiters += 1
        entry.lock.acquire()
        try:
            yield
        finally:
            entry.lock.release()
            with self._guard:
                entry.waiters -= 1
                if entry.waiters <= 0 and self._locks.get(normalized) is entry:
                    del self._locks[normalized]
