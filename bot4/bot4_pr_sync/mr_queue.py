"""Per-MR serial queue for Bot4 webhook handling."""

from __future__ import annotations

import os
import threading
import time
import traceback
from collections import deque
from typing import Callable, Optional, TypeVar

from shared.logging.console import log

T = TypeVar("T")

DEFAULT_LANE_TTL_SECONDS = 3600
DEFAULT_GC_MIN_INTERVAL_SECONDS = 60
DEFAULT_MAX_CONCURRENT = 10


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class _MrLane:
    def __init__(
        self,
        key: str,
        *,
        time_fn: Callable[[], float],
        on_became_idle: Optional[Callable[[], None]] = None,
        acquire_slot: Optional[Callable[[], None]] = None,
        release_slot: Optional[Callable[[], None]] = None,
    ) -> None:
        self._key = key
        self._time = time_fn
        self._on_became_idle = on_became_idle
        self._acquire_slot = acquire_slot
        self._release_slot = release_slot
        self._lock = threading.Lock()
        self._queue: deque[Callable[[], None]] = deque()
        # Drain loop running (may be between tasks with active_workers==0).
        self._drain_running = False
        self._active_workers = 0
        self.last_used_at = time_fn()

    def has_queued_work(self) -> bool:
        with self._lock:
            return bool(self._queue)

    def is_active(self) -> bool:
        with self._lock:
            return self._drain_running or self._active_workers > 0

    def is_reclaimable(self, *, now: float, ttl_seconds: float) -> bool:
        """True when empty, no worker/drain, and idle longer than ``ttl_seconds``."""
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
                    name=f"bot4-mr-{self._key.replace('/', '-')}",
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
                log("bot4", f"mr queue start key={self._key} pending={remaining}")
                if self._acquire_slot is not None:
                    self._acquire_slot()
                try:
                    work()
                except Exception:
                    log(
                        "bot4",
                        f"mr queue task failed key={self._key}\n{traceback.format_exc()}",
                    )
                except BaseException as exc:
                    # Still clear active_workers in finally; do not leave drain wedged.
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    log(
                        "bot4",
                        f"mr queue task failed key={self._key}\n{traceback.format_exc()}",
                    )
                finally:
                    if self._release_slot is not None:
                        self._release_slot()
                    with self._lock:
                        self._active_workers -= 1
                        self.last_used_at = self._time()
                    if self._on_became_idle is not None:
                        self._on_became_idle()
        finally:
            # Always clear drain state, even on BaseException, so lanes stay GC-able.
            restart = False
            became_idle = False
            with self._lock:
                if self._queue:
                    # Work arrived while exiting; keep ownership and restart.
                    restart = True
                    self.last_used_at = self._time()
                else:
                    self._drain_running = False
                    self.last_used_at = self._time()
                    became_idle = self._active_workers == 0
            if restart:
                threading.Thread(
                    target=self._drain,
                    name=f"bot4-mr-{self._key.replace('/', '-')}",
                    daemon=True,
                ).start()
            elif became_idle and self._on_became_idle is not None:
                self._on_became_idle()


class MrSyncQueue:
    """Serialize Bot4 handling per ``owner/repo#mr``; different MRs run in parallel."""

    def __init__(
        self,
        *,
        time_fn: Callable[[], float] = time.monotonic,
        lane_ttl_seconds: Optional[float] = None,
        gc_min_interval_seconds: Optional[float] = None,
        max_concurrent: Optional[int] = None,
    ) -> None:
        self._time = time_fn
        self._guard = threading.Lock()
        self._lanes: dict[str, _MrLane] = {}
        if lane_ttl_seconds is None:
            lane_ttl_seconds = _env_float(
                "MR_SYNC_QUEUE_LANE_TTL_SECONDS", DEFAULT_LANE_TTL_SECONDS
            )
        if gc_min_interval_seconds is None:
            gc_min_interval_seconds = _env_float(
                "MR_SYNC_QUEUE_GC_MIN_INTERVAL_SECONDS",
                DEFAULT_GC_MIN_INTERVAL_SECONDS,
            )
        if max_concurrent is None:
            max_concurrent = _env_int(
                "BOT4_WEBHOOK_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT
            )
        self._lane_ttl_seconds = max(0.0, float(lane_ttl_seconds))
        self._gc_min_interval_seconds = max(0.0, float(gc_min_interval_seconds))
        self._max_concurrent = max(1, int(max_concurrent))
        self._slots = threading.BoundedSemaphore(self._max_concurrent)
        self._last_gc_at = 0.0

    @property
    def lane_count(self) -> int:
        with self._guard:
            return len(self._lanes)

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    def submit(self, key: str, work: Callable[[], None]) -> int:
        with self._guard:
            lane = self._lane_unlocked(key)
            depth = lane.submit(work)
            self._maybe_gc_unlocked()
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

    def gc_idle_lanes(self, *, now: Optional[float] = None) -> int:
        """Remove idle empty lanes older than TTL. Returns number removed."""
        with self._guard:
            return self._gc_idle_lanes_unlocked(now=now)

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
                "bot4",
                f"mr queue gc removed={len(to_remove)} remaining={len(self._lanes)}",
            )
        return len(to_remove)

    def _on_lane_became_idle(self) -> None:
        with self._guard:
            self._maybe_gc_unlocked()

    def _acquire_slot(self) -> None:
        self._slots.acquire()

    def _release_slot(self) -> None:
        self._slots.release()

    def _lane_unlocked(self, key: str) -> _MrLane:
        normalized = (key or "").strip() or "__unknown__"
        lane = self._lanes.get(normalized)
        if lane is None:
            lane = _MrLane(
                normalized,
                time_fn=self._time,
                on_became_idle=self._on_lane_became_idle,
                acquire_slot=self._acquire_slot,
                release_slot=self._release_slot,
            )
            self._lanes[normalized] = lane
        return lane
