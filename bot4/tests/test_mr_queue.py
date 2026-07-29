"""Tests for MrSyncQueue per-MR lane lifecycle and idle GC."""

from __future__ import annotations

import threading
import time

from bot4_pr_sync.mr_queue import MrSyncQueue


class _FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_same_key_reuses_same_lane_while_active() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=3600, gc_min_interval_seconds=0)
    started = threading.Event()
    release = threading.Event()

    def block() -> None:
        started.set()
        release.wait(timeout=5)

    t1 = threading.Thread(target=lambda: queue.run("openJiuwen/agent-core#1", block))
    t1.start()
    assert started.wait(timeout=2)

    lane_while_active = queue._lanes["openJiuwen/agent-core#1"]
    # Second submit while first still running must reuse the same lane object.
    queued = threading.Event()

    def second() -> None:
        queued.set()

    depth = queue.submit("openJiuwen/agent-core#1", second)
    assert depth >= 1
    assert queue._lanes["openJiuwen/agent-core#1"] is lane_while_active

    release.set()
    t1.join(timeout=5)
    assert queued.wait(timeout=2)
    assert queue.lane_count == 1


def test_idle_empty_lane_removed_after_ttl() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=60, gc_min_interval_seconds=0)
    queue.run("repo#1", lambda: None)
    assert queue.lane_count == 1

    clock.advance(59)
    removed = queue.gc_idle_lanes()
    assert removed == 0
    assert queue.lane_count == 1

    clock.advance(1)
    removed = queue.gc_idle_lanes()
    assert removed == 1
    assert queue.lane_count == 0


def test_active_lane_not_removed() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=1, gc_min_interval_seconds=0)
    started = threading.Event()
    release = threading.Event()

    def block() -> None:
        started.set()
        release.wait(timeout=5)

    t = threading.Thread(target=lambda: queue.run("repo#9", block))
    t.start()
    assert started.wait(timeout=2)

    clock.advance(100)
    removed = queue.gc_idle_lanes()
    assert removed == 0
    assert queue.lane_count == 1
    assert "repo#9" in queue._lanes

    release.set()
    t.join(timeout=5)


def test_queued_lane_not_removed() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=1, gc_min_interval_seconds=0)
    gate = threading.Event()
    first_started = threading.Event()

    def first() -> None:
        first_started.set()
        gate.wait(timeout=5)

    def second() -> None:
        return None

    t = threading.Thread(target=lambda: queue.run("repo#2", first))
    t.start()
    assert first_started.wait(timeout=2)
    # Enqueue behind the active worker; lane has queued work.
    queue.submit("repo#2", second)
    assert queue._lanes["repo#2"].has_queued_work()

    clock.advance(100)
    removed = queue.gc_idle_lanes()
    assert removed == 0
    assert queue.lane_count == 1

    gate.set()
    t.join(timeout=5)


def test_after_gc_fresh_lane_still_serializes_same_key() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=10, gc_min_interval_seconds=0)
    queue.run("repo#7", lambda: None)
    old_lane = queue._lanes["repo#7"]

    clock.advance(10)
    assert queue.gc_idle_lanes() == 1
    assert queue.lane_count == 0

    order: list[int] = []
    lock = threading.Lock()
    mid = threading.Event()
    go = threading.Event()

    def first() -> None:
        with lock:
            order.append(1)
        mid.set()
        go.wait(timeout=5)
        with lock:
            order.append(2)

    def second() -> None:
        with lock:
            order.append(3)

    t1 = threading.Thread(target=lambda: queue.run("repo#7", first))
    t1.start()
    assert mid.wait(timeout=2)
    new_lane = queue._lanes["repo#7"]
    assert new_lane is not old_lane

    t2 = threading.Thread(target=lambda: queue.run("repo#7", second))
    t2.start()
    # Give t2 time to enqueue on the same fresh lane.
    time.sleep(0.05)
    go.set()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert order == [1, 2, 3]
    assert queue._lanes["repo#7"] is new_lane


def test_maybe_gc_runs_after_submit_when_interval_elapsed() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=5, gc_min_interval_seconds=1)
    queue.run("a#1", lambda: None)
    queue.run("b#1", lambda: None)
    assert queue.lane_count == 2

    clock.advance(5)
    # Interval not elapsed → submit must not GC yet.
    queue._last_gc_at = clock.now
    queue.run("c#1", lambda: None)
    assert queue.lane_count == 3

    # Interval elapsed → submit triggers GC of idle a/b (past TTL); c just used stays.
    clock.advance(1)
    queue._last_gc_at = clock.now - 10
    queue.run("d#1", lambda: None)
    assert "a#1" not in queue._lanes
    assert "b#1" not in queue._lanes
    assert "c#1" in queue._lanes
    assert "d#1" in queue._lanes


def test_work_exception_still_allows_gc_after_ttl() -> None:
    """active_workers must clear in finally so a failing task cannot pin the lane forever."""
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=10, gc_min_interval_seconds=0)
    done = threading.Event()

    def boom() -> None:
        try:
            raise RuntimeError("boom")
        finally:
            done.set()

    queue.submit("repo#err", boom)
    assert done.wait(timeout=2)
    # Drain thread may still be exiting; wait until idle.
    deadline = time.time() + 2
    while time.time() < deadline and queue._lanes["repo#err"].is_active():
        time.sleep(0.01)
    assert queue._lanes["repo#err"].is_active() is False
    assert queue._lanes["repo#err"]._active_workers == 0

    clock.advance(10)
    assert queue.gc_idle_lanes() == 1
    assert queue.lane_count == 0


def test_base_exception_still_clears_drain_and_allows_gc() -> None:
    clock = _FakeClock()
    queue = MrSyncQueue(time_fn=clock, lane_ttl_seconds=5, gc_min_interval_seconds=0)
    done = threading.Event()

    class _Fatal(BaseException):
        pass

    def boom() -> None:
        done.set()
        raise _Fatal("fatal")

    queue.submit("repo#fatal", boom)
    assert done.wait(timeout=2)
    deadline = time.time() + 2
    while time.time() < deadline:
        lane = queue._lanes.get("repo#fatal")
        if lane is not None and not lane.is_active():
            break
        time.sleep(0.01)

    lane = queue._lanes["repo#fatal"]
    assert lane.is_active() is False
    assert lane._active_workers == 0

    clock.advance(5)
    assert queue.gc_idle_lanes() == 1
    assert queue.lane_count == 0


def test_default_time_fn_is_monotonic() -> None:
    queue = MrSyncQueue()
    assert queue._time is time.monotonic


def test_max_concurrent_limits_parallel_work() -> None:
    queue = MrSyncQueue(max_concurrent=1, lane_ttl_seconds=3600, gc_min_interval_seconds=0)
    started = threading.Event()
    release = threading.Event()
    second_started = threading.Event()

    def first() -> None:
        started.set()
        release.wait(timeout=5)

    def second() -> None:
        second_started.set()

    t1 = threading.Thread(target=lambda: queue.run("repo#a", first))
    t1.start()
    assert started.wait(timeout=2)

    t2 = threading.Thread(target=lambda: queue.run("repo#b", second))
    t2.start()
    # Second must wait for the global slot held by first.
    assert second_started.wait(timeout=0.2) is False

    release.set()
    t1.join(timeout=5)
    assert second_started.wait(timeout=2)
    t2.join(timeout=5)
