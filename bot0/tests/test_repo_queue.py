"""Tests for per-repo merge serial queue."""

from __future__ import annotations

import threading
import time

from bot0_gitcode_sync.repo_queue import RepoMergeQueue, reset_repo_merge_queue


def test_same_repo_runs_serially() -> None:
    queue = RepoMergeQueue()
    order: list[str] = []
    gate = threading.Event()
    release = threading.Event()

    def first() -> None:
        order.append("start-1")
        gate.set()
        release.wait(timeout=5)
        order.append("end-1")

    def second() -> None:
        order.append("start-2")
        order.append("end-2")

    queue.submit("openJiuwen/test-sync", first)
    assert gate.wait(timeout=2)
    queue.submit("openJiuwen/test-sync", second)
    time.sleep(0.05)
    assert order == ["start-1"]

    release.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if order == ["start-1", "end-1", "start-2", "end-2"]:
            break
        time.sleep(0.02)
    assert order == ["start-1", "end-1", "start-2", "end-2"]


def test_different_repos_run_in_parallel() -> None:
    queue = RepoMergeQueue()
    active = {"a": False, "b": False}
    overlap = threading.Event()
    done = threading.Event()
    counter = {"n": 0}

    def worker(key: str) -> None:
        active[key] = True
        if active["a"] and active["b"]:
            overlap.set()
        time.sleep(0.1)
        counter["n"] += 1
        if counter["n"] == 2:
            done.set()

    queue.submit("org/repo-a", lambda: worker("a"))
    queue.submit("org/repo-b", lambda: worker("b"))
    assert overlap.wait(timeout=2)
    assert done.wait(timeout=2)


def test_run_blocks_until_complete() -> None:
    queue = RepoMergeQueue()
    seen: list[int] = []

    value = queue.run("org/repo", lambda: seen.append(1) or 42)
    assert value == 42
    assert seen == [1]


def test_reset_repo_merge_queue_isolates_tests() -> None:
    reset_repo_merge_queue()
    from bot0_gitcode_sync.repo_queue import get_repo_merge_queue

    queue = get_repo_merge_queue()
    seen: list[str] = []

    queue.submit("org/repo", lambda: seen.append("ok"))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if seen == ["ok"]:
            break
        time.sleep(0.02)
    assert seen == ["ok"]
