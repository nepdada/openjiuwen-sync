"""Per-MR serial queue for Bot4 webhook handling."""

from __future__ import annotations

import threading
import traceback
from collections import deque
from typing import Callable, TypeVar

from shared.logging.console import log

T = TypeVar("T")


class _MrLane:
    def __init__(self, key: str) -> None:
        self._key = key
        self._lock = threading.Lock()
        self._queue: deque[Callable[[], None]] = deque()
        self._active = False

    def submit(self, work: Callable[[], None]) -> int:
        with self._lock:
            self._queue.append(work)
            depth = len(self._queue)
            if not self._active:
                self._active = True
                threading.Thread(
                    target=self._drain,
                    name=f"bot4-mr-{self._key.replace('/', '-')}",
                    daemon=True,
                ).start()
            return depth

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._active = False
                    return
                work = self._queue.popleft()
                remaining = len(self._queue)
            log("bot4", f"mr queue start key={self._key} pending={remaining}")
            try:
                work()
            except Exception:
                log(
                    "bot4",
                    f"mr queue task failed key={self._key}\n{traceback.format_exc()}",
                )


class MrSyncQueue:
    """Serialize Bot4 handling per ``owner/repo#mr``; different MRs run in parallel."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._lanes: dict[str, _MrLane] = {}

    def submit(self, key: str, work: Callable[[], None]) -> int:
        lane = self._lane(key)
        depth = lane.submit(work)
        if depth > 1:
            log("bot4", f"mr queue enqueue key={key} depth={depth}")
        return depth

    def run(self, key: str, work: Callable[[], T]) -> T:
        done = threading.Event()
        result: list[T] = []
        error: list[BaseException] = []

        def wrapped() -> None:
            try:
                result.append(work())
            except BaseException as exc:  # noqa: BLE001 - propagate to waiter
                error.append(exc)
            finally:
                done.set()

        self.submit(key, wrapped)
        done.wait()
        if error:
            raise error[0]
        return result[0]

    def _lane(self, key: str) -> _MrLane:
        normalized = (key or "").strip() or "__unknown__"
        with self._guard:
            lane = self._lanes.get(normalized)
            if lane is None:
                lane = _MrLane(normalized)
                self._lanes[normalized] = lane
            return lane
