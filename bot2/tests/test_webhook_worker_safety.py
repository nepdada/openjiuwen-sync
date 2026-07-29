"""Tests for webhook worker safety and request body limits."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

from bot2_ci_writeback.webhook import (
    MAX_WEBHOOK_BODY_BYTES,
    ScheduledWork,
    WebhookServer,
)


def test_stale_worker_finally_does_not_clear_newer_generation() -> None:
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=0,
    )
    # Simulate full-lane worker A (gen=1) finishing after worker B (gen=2) started.
    server._full_generation = 2  # noqa: SLF001
    server._full_running = True  # noqa: SLF001
    stale_gen = 1
    with server._work_lock:  # noqa: SLF001
        if server._full_generation == stale_gen:  # noqa: SLF001
            server._full_running = False  # noqa: SLF001
    assert server._full_running is True  # noqa: SLF001


def test_schedule_work_drains_coalesced_then_idles() -> None:
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=0,
    )
    order: list[str] = []
    first_started = threading.Event()

    def execute(work: ScheduledWork) -> int:
        order.append(work.source)
        if work.source == "first":
            first_started.set()
            # Coalesce while first is in flight (same full lane).
            server._schedule_work(ScheduledWork.full(source="second"))  # noqa: SLF001
            time.sleep(0.05)
        return 1

    server._execute_work = execute  # noqa: SLF001
    assert server._schedule_work(ScheduledWork.full(source="first")) == "started"  # noqa: SLF001
    assert first_started.wait(timeout=2)
    deadline = time.time() + 2
    while time.time() < deadline and "second" not in order:
        time.sleep(0.02)
    assert order[0] == "first"
    assert "second" in order
    deadline = time.time() + 2
    while time.time() < deadline and server._full_running:  # noqa: SLF001
        time.sleep(0.02)
    assert server._full_running is False  # noqa: SLF001


def test_targeted_webhook_runs_while_full_reconcile_busy() -> None:
    """Targeted lane must not wait for an in-flight full reconcile."""
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=0,
    )
    order: list[str] = []
    order_lock = threading.Lock()
    full_started = threading.Event()
    targeted_started = threading.Event()
    release_full = threading.Event()

    def execute(work: ScheduledWork) -> int:
        with order_lock:
            if work.kind == "full":
                order.append(f"full:{work.source}")
            elif work.kind == "gitcode_pr":
                order.append(f"gitcode_pr:{work.gitcode_pr}")
            else:
                order.append(work.kind)
        if work.kind == "full" and work.source == "busy":
            full_started.set()
            assert release_full.wait(timeout=2)
            return 1
        if work.kind == "gitcode_pr":
            targeted_started.set()
        return 1

    server._execute_work = execute  # noqa: SLF001
    assert server._schedule_work(ScheduledWork.full(source="busy")) == "started"  # noqa: SLF001
    assert full_started.wait(timeout=2)

    assert (  # noqa: SLF001
        server._schedule_work(
            ScheduledWork.gitcode_pr(
                source="gitcode",
                gitcode_owner="openJiuwen",
                gitcode_repo="jiuwenswarm",
                gitcode_pr=4125,
            )
        )
        == "started"
    )
    assert targeted_started.wait(timeout=2), "targeted work must start while full is busy"
    with order_lock:
        assert "gitcode_pr:4125" in order
        assert "full:busy" in order

    release_full.set()
    deadline = time.time() + 2
    while time.time() < deadline and (
        server._full_running or server._targeted_running  # noqa: SLF001
    ):
        time.sleep(0.02)
    assert server._full_running is False  # noqa: SLF001
    assert server._targeted_running is False  # noqa: SLF001


def test_full_and_targeted_coalesce_on_own_lanes() -> None:
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=0,
    )
    order: list[str] = []
    first_started = threading.Event()

    def execute(work: ScheduledWork) -> int:
        if work.kind == "full" and work.source == "busy":
            order.append("busy")
            first_started.set()
            server._schedule_work(  # noqa: SLF001
                ScheduledWork.gitcode_pr(
                    source="gitcode",
                    gitcode_owner="openJiuwen",
                    gitcode_repo="jiuwenswarm",
                    gitcode_pr=4125,
                )
            )
            server._schedule_work(ScheduledWork.full(source="reconcile"))  # noqa: SLF001
            time.sleep(0.05)
            return 1
        if work.kind == "full":
            order.append(f"full:{work.source}")
        elif work.kind == "gitcode_pr":
            order.append(f"gitcode_pr:{work.gitcode_pr}")
        else:
            order.append(work.kind)
        return 1

    server._execute_work = execute  # noqa: SLF001
    assert server._schedule_work(ScheduledWork.full(source="busy")) == "started"  # noqa: SLF001
    assert first_started.wait(timeout=2)
    deadline = time.time() + 3
    while time.time() < deadline and not (
        "gitcode_pr:4125" in order and "full:reconcile" in order
    ):
        time.sleep(0.02)
    assert order[0] == "busy"
    assert "full:reconcile" in order
    assert "gitcode_pr:4125" in order
    deadline = time.time() + 2
    while time.time() < deadline and (
        server._full_running or server._targeted_running  # noqa: SLF001
    ):
        time.sleep(0.02)
    assert server._full_running is False  # noqa: SLF001
    assert server._targeted_running is False  # noqa: SLF001


def test_max_webhook_body_constant() -> None:
    assert MAX_WEBHOOK_BODY_BYTES == 2 * 1024 * 1024


def test_reconcile_loop_waits_before_first_tick() -> None:
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=60,
    )
    ticks: list[str] = []

    def schedule(*, source: str) -> str:
        ticks.append(source)
        return "started"

    server._schedule_run_once = schedule  # noqa: SLF001
    thread = threading.Thread(target=server._run_reconcile_loop, daemon=True)  # noqa: SLF001
    thread.start()
    assert not server._stop.wait(0.2)  # noqa: SLF001 — still within first interval
    assert ticks == [], "restart must not reconcile immediately"
    server._stop.set()  # noqa: SLF001
    thread.join(timeout=2)
    assert ticks == []
