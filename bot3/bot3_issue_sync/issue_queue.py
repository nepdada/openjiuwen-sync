"""Per-issue serial queue for Bot3 webhook handling."""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from typing import Callable, Optional

from .logutil import log

DEFAULT_LANE_TTL_SECONDS = 3600.0
DEFAULT_GC_MIN_INTERVAL_SECONDS = 60.0
DEFAULT_MAX_CONCURRENT = 10
DEFAULT_QUEUE_MAX_SIZE = 500


class _IssueLane:
    def __init__(
        self,
        key: str,
        *,
        time_fn: Callable[[], float],
        on_became_idle: Optional[Callable[[], None]] = None,
        acquire_slot: Optional[Callable[[], None]] = None,
        release_slot: Optional[Callable[[], None]] = None,
        on_task_finished: Optional[Callable[[], None]] = None,
    ) -> None:
        self._key = key
        self._time = time_fn
        self._on_became_idle = on_became_idle
        self._acquire_slot = acquire_slot
        self._release_slot = release_slot
        self._on_task_finished = on_task_finished
        self._lock = threading.Lock()
        self._queue: deque[Callable[[], None]] = deque()
        self._drain_running = False
        self._active_workers = 0
        self.last_used_at = time_fn()

    def queued_depth(self) -> int:
        with self._lock:
            return len(self._queue)

    def is_reclaimable(self, *, now: float, ttl_seconds: float) -> bool:
        with self._lock:
            if self._drain_running or self._active_workers > 0 or self._queue:
                return False
            return (now - self.last_used_at) >= ttl_seconds

    def submit(self, work: Callable[[], None]) -> int:
        with self._lock:
            self.last_used_at = self._time()
            self._queue.append(work)
            depth = len(self._queue)
            if not self._drain_running:
                self._drain_running = True
                threading.Thread(
                    target=self._drain,
                    name=f"bot3-issue-{self._key.replace('/', '-')[:80]}",
                    daemon=True,
                ).start()
            return depth

    def _drain(self) -> None:
        try:
            while True:
                with self._lock:
                    if not self._queue:
                        break
                    work = self._queue.popleft()
                    remaining = len(self._queue)
                    self._active_workers += 1
                    self.last_used_at = self._time()
                log(
                    "bot3",
                    f"issue queue start key={self._key} pending={remaining}",
                    verbose=True,
                )
                if self._acquire_slot is not None:
                    self._acquire_slot()
                try:
                    work()
                except Exception:
                    log(
                        "bot3",
                        f"issue queue task failed key={self._key}\n{traceback.format_exc()}",
                    )
                except BaseException as exc:
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    log(
                        "bot3",
                        f"issue queue task failed key={self._key}\n{traceback.format_exc()}",
                    )
                finally:
                    if self._release_slot is not None:
                        self._release_slot()
                    with self._lock:
                        self._active_workers -= 1
                        self.last_used_at = self._time()
                    if self._on_task_finished is not None:
                        self._on_task_finished()
                    if self._on_became_idle is not None:
                        self._on_became_idle()
        finally:
            restart = False
            became_idle = False
            with self._lock:
                if self._queue:
                    restart = True
                    self.last_used_at = self._time()
                else:
                    self._drain_running = False
                    self.last_used_at = self._time()
                    became_idle = self._active_workers == 0
            if restart:
                threading.Thread(
                    target=self._drain,
                    name=f"bot3-issue-{self._key.replace('/', '-')[:80]}",
                    daemon=True,
                ).start()
            elif became_idle and self._on_became_idle is not None:
                self._on_became_idle()


class IssueSyncQueue:
    """Serialize Bot3 handling per lane key; different lanes run in parallel."""

    def __init__(
        self,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        lane_ttl_seconds: float = DEFAULT_LANE_TTL_SECONDS,
        gc_min_interval_seconds: float = DEFAULT_GC_MIN_INTERVAL_SECONDS,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        queue_max_size: int = DEFAULT_QUEUE_MAX_SIZE,
        on_capacity_freed: Optional[Callable[[], None]] = None,
    ) -> None:
        self._time = time_fn
        self._guard = threading.Lock()
        self._lanes: dict[str, _IssueLane] = {}
        self._lane_ttl_seconds = max(0.0, float(lane_ttl_seconds))
        self._gc_min_interval_seconds = max(0.0, float(gc_min_interval_seconds))
        self._max_concurrent = max(1, int(max_concurrent))
        self._queue_max_size = max(1, int(queue_max_size))
        self._slots = threading.BoundedSemaphore(self._max_concurrent)
        self._last_gc_at = 0.0
        self._queued_total = 0
        self._on_capacity_freed = on_capacity_freed

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    @property
    def queue_max_size(self) -> int:
        return self._queue_max_size

    def queued_count(self) -> int:
        with self._guard:
            return self._queued_total

    def has_capacity(self) -> bool:
        with self._guard:
            return self._queued_total < self._queue_max_size

    def try_submit(self, key: str, work: Callable[[], None]) -> bool:
        """Enqueue when under ``queue_max_size``. Returns False if at capacity."""
        with self._guard:
            if self._queued_total >= self._queue_max_size:
                return False
            lane = self._lane_unlocked(key)

            def tracked() -> None:
                try:
                    work()
                finally:
                    with self._guard:
                        self._queued_total = max(0, self._queued_total - 1)

            self._queued_total += 1
            depth = lane.submit(tracked)
            self._maybe_gc_unlocked()
        if depth > 1:
            log(
                "bot3",
                f"issue queue enqueue key={key} depth={depth}",
                verbose=True,
            )
        return True

    def _maybe_gc_unlocked(self) -> None:
        now = self._time()
        if self._gc_min_interval_seconds > 0 and (
            now - self._last_gc_at < self._gc_min_interval_seconds
        ):
            return
        self._gc_idle_lanes_unlocked(now=now)

    def _gc_idle_lanes_unlocked(self, *, now: Optional[float] = None) -> int:
        current = self._time() if now is None else now
        ttl = self._lane_ttl_seconds
        to_remove = [
            key
            for key, lane in self._lanes.items()
            if lane.is_reclaimable(now=current, ttl_seconds=ttl)
        ]
        for key in to_remove:
            del self._lanes[key]
        self._last_gc_at = current
        if to_remove:
            log(
                "bot3",
                f"issue queue gc removed={len(to_remove)} remaining={len(self._lanes)}",
                verbose=True,
            )
        return len(to_remove)

    def _on_lane_became_idle(self) -> None:
        with self._guard:
            self._maybe_gc_unlocked()

    def _on_task_finished(self) -> None:
        callback = self._on_capacity_freed
        if callback is not None:
            callback()

    def _acquire_slot(self) -> None:
        self._slots.acquire()

    def _release_slot(self) -> None:
        self._slots.release()

    def _lane_unlocked(self, key: str) -> _IssueLane:
        normalized = (key or "").strip() or "__unknown__"
        lane = self._lanes.get(normalized)
        if lane is None:
            lane = _IssueLane(
                normalized,
                time_fn=self._time,
                on_became_idle=self._on_lane_became_idle,
                acquire_slot=self._acquire_slot,
                release_slot=self._release_slot,
                on_task_finished=self._on_task_finished,
            )
            self._lanes[normalized] = lane
        return lane
