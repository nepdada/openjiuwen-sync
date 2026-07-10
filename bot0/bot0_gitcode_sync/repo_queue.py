"""Per-GitCode-repo serial queue for merge event handling."""

from __future__ import annotations

import threading
import traceback
from collections import deque
from typing import Callable, Optional, TypeVar

from shared.logging.console import log

T = TypeVar("T")


class _RepoLane:
    def __init__(self, repo_full: str) -> None:
        self._repo_full = repo_full
        self._lock = threading.Lock()
        self._queue: deque[Callable[[], None]] = deque()
        self._active = False

    @property
    def repo_full(self) -> str:
        return self._repo_full

    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def submit(self, work: Callable[[], None]) -> int:
        with self._lock:
            self._queue.append(work)
            depth = len(self._queue)
            if not self._active:
                self._active = True
                threading.Thread(
                    target=self._drain,
                    name=f"bot0-repo-{self._repo_full.replace('/', '-')}",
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
            log(
                "bot0",
                f"repo queue start repo={self._repo_full} pending={remaining}",
            )
            try:
                work()
            except Exception:
                log(
                    "bot0",
                    f"repo queue task failed repo={self._repo_full}\n{traceback.format_exc()}",
                )


class RepoMergeQueue:
    """Serialize merge handling per ``owner/repo``; different repos run in parallel."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._lanes: dict[str, _RepoLane] = {}

    def submit(self, repo_full: str, work: Callable[[], None]) -> int:
        lane = self._lane(repo_full)
        depth = lane.submit(work)
        if depth > 1:
            log(
                "bot0",
                f"repo queue enqueue repo={repo_full} depth={depth}",
            )
        return depth

    def run(self, repo_full: str, work: Callable[[], T]) -> T:
        done = threading.Event()
        result: list[T] = []
        error: list[BaseException] = []

        def wrapped() -> None:
            try:
                result.append(work())
            except BaseException as exc:
                error.append(exc)
            finally:
                done.set()

        self.submit(repo_full, wrapped)
        done.wait()
        if error:
            raise error[0]
        return result[0]

    def pending_count(self, repo_full: str) -> int:
        with self._guard:
            lane = self._lanes.get(repo_full)
        if lane is None:
            return 0
        return lane.pending_count()

    def _lane(self, repo_full: str) -> _RepoLane:
        key = (repo_full or "").strip()
        if not key:
            raise ValueError("repo_full is required")
        with self._guard:
            lane = self._lanes.get(key)
            if lane is None:
                lane = _RepoLane(key)
                self._lanes[key] = lane
            return lane


_default_queue: Optional[RepoMergeQueue] = None
_default_queue_lock = threading.Lock()


def get_repo_merge_queue() -> RepoMergeQueue:
    global _default_queue
    with _default_queue_lock:
        if _default_queue is None:
            _default_queue = RepoMergeQueue()
        return _default_queue


def reset_repo_merge_queue() -> None:
    """Replace the process-global queue (tests only)."""
    global _default_queue
    with _default_queue_lock:
        _default_queue = RepoMergeQueue()


def enqueue_repo_merge(repo_full: str, work: Callable[[], None]) -> int:
    return get_repo_merge_queue().submit(repo_full, work)


def run_repo_merge(repo_full: str, work: Callable[[], T]) -> T:
    return get_repo_merge_queue().run(repo_full, work)
