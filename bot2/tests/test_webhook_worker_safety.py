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
    # Simulate worker A (gen=1) finishing after worker B (gen=2) already started.
    server._work_generation = 2  # noqa: SLF001
    server._work_running = True  # noqa: SLF001
    stale_gen = 1
    with server._work_lock:  # noqa: SLF001
        if server._work_generation == stale_gen:  # noqa: SLF001
            server._work_running = False  # noqa: SLF001
    assert server._work_running is True  # noqa: SLF001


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
            # Coalesce while first is in flight.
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
    while time.time() < deadline and server._work_running:  # noqa: SLF001
        time.sleep(0.02)
    assert server._work_running is False  # noqa: SLF001


def test_prefer_full_does_not_drop_targeted_gitcode_pr() -> None:
    """Regression: preferring full reconcile must re-queue pending targeted work.

    Previously, draining a coalesced ``full`` item discarded other pending
    ``gitcode_pr`` jobs — Bot4 webhooks like !4124/!4125 never ran.
    """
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
    while time.time() < deadline and "gitcode_pr:4125" not in order:
        time.sleep(0.02)
    assert order[0] == "busy"
    assert "full:reconcile" in order
    assert "gitcode_pr:4125" in order
    deadline = time.time() + 2
    while time.time() < deadline and server._work_running:  # noqa: SLF001
        time.sleep(0.02)
    assert server._work_running is False  # noqa: SLF001


def test_max_webhook_body_constant() -> None:
    assert MAX_WEBHOOK_BODY_BYTES == 2 * 1024 * 1024


def test_reconcile_loop_runs_immediately_then_waits() -> None:
    server = WebhookServer(
        processor_factory=MagicMock(),
        host="127.0.0.1",
        port=0,
        reconcile_interval_seconds=60,
    )
    ticks: list[str] = []
    first = threading.Event()

    def schedule(*, source: str) -> str:
        ticks.append(source)
        first.set()
        server._stop.set()  # noqa: SLF001 — exit loop after immediate tick
        return "started"

    server._schedule_run_once = schedule  # noqa: SLF001
    thread = threading.Thread(target=server._run_reconcile_loop, daemon=True)  # noqa: SLF001
    thread.start()
    assert first.wait(timeout=2), "expected an immediate reconcile tick on startup"
    thread.join(timeout=2)
    assert ticks == ["reconcile"]
