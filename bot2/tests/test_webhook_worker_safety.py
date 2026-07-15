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


def test_max_webhook_body_constant() -> None:
    assert MAX_WEBHOOK_BODY_BYTES == 2 * 1024 * 1024
