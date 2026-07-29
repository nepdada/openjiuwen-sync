"""Tests for per-PR work locks used by dual-lane webhook workers."""

from __future__ import annotations

import threading
import time

from bot2_ci_writeback.pr_locks import PerPrLocks


def test_per_pr_locks_serialize_same_key() -> None:
    locks = PerPrLocks()
    order: list[str] = []
    started = threading.Event()
    release = threading.Event()

    def first() -> None:
        with locks.hold("owner/repo#1"):
            order.append("first-enter")
            started.set()
            assert release.wait(timeout=2)
            order.append("first-exit")

    def second() -> None:
        assert started.wait(timeout=2)
        with locks.hold("owner/repo#1"):
            order.append("second")

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    assert started.wait(timeout=2)
    time.sleep(0.05)
    assert order == ["first-enter"]
    release.set()
    t1.join(timeout=2)
    t2.join(timeout=2)
    assert order == ["first-enter", "first-exit", "second"]
    assert len(locks) == 0


def test_per_pr_locks_allow_different_keys_parallel() -> None:
    locks = PerPrLocks()
    both_held = threading.Event()
    a_holding = threading.Event()
    b_holding = threading.Event()
    release = threading.Event()

    def hold_a() -> None:
        with locks.hold("owner/repo#1"):
            a_holding.set()
            assert b_holding.wait(timeout=2)
            both_held.set()
            assert release.wait(timeout=2)

    def hold_b() -> None:
        with locks.hold("owner/repo#2"):
            b_holding.set()
            assert a_holding.wait(timeout=2)
            assert both_held.wait(timeout=2)
            assert release.wait(timeout=2)

    t1 = threading.Thread(target=hold_a)
    t2 = threading.Thread(target=hold_b)
    t1.start()
    t2.start()
    assert both_held.wait(timeout=2)
    assert len(locks) == 2
    release.set()
    t1.join(timeout=2)
    t2.join(timeout=2)
    assert len(locks) == 0


def test_per_pr_locks_are_reentrant_and_evict_when_idle() -> None:
    locks = PerPrLocks()
    with locks.hold("owner/repo#1"):
        assert len(locks) == 1
        with locks.hold("owner/repo#1"):
            assert len(locks) == 1
    assert len(locks) == 0
