"""Tests for Bot3 async webhook queue and durable pending."""

from __future__ import annotations

import json
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from bot3_issue_sync.config import Bot3Config
from bot3_issue_sync.events import IssueOpened
from bot3_issue_sync.issue_queue import IssueSyncQueue
from bot3_issue_sync.lane_keys import (
    canonical_pair_key,
    resolve_gitcode_lane_key,
)
from bot3_issue_sync.server import start_server
from bot3_issue_sync.state import IssueMapping, StateStore, reset_state_stores
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _config(tmp_path: Path, **overrides: Any) -> Bot3Config:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        }
    )
    base: dict[str, Any] = dict(
        github_app=None,
        mirror_map=mirror,
        data_dir=tmp_path,
        state_file=tmp_path / "state.json",
        host="127.0.0.1",
        port=0,
        webhook_secret="secret",
        enable_reopen_sync=True,
        api_retry_attempts=1,
        api_timeout_seconds=5,
        webhook_max_concurrent=2,
        webhook_queue_max_size=2,
        pending_webhook_max=10,
        state_reload_on_save=False,
        state_pretty_json=False,
        deferred_retry_base_seconds=1.0,
        deferred_retry_max_seconds=60.0,
        deferred_retry_max_attempts=20,
        pending_drain_interval_seconds=0,
    )
    base.update(overrides)
    return Bot3Config(**base)  # type: ignore[arg-type]


def test_lane_key_canonical_when_mapped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "s.json")
    store.put_issue(
        IssueMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_issue_number=9,
            github_repo="openJiuwen-ai/test-sync",
            github_issue_number=90,
        )
    )
    event = IssueOpened(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_issue_number=9,
        gitcode_issue_id="1",
        title="t",
        body="b",
        html_url="https://gitcode.com/x",
        delivery_id="d1",
    )
    assert resolve_gitcode_lane_key(store, event) == canonical_pair_key(
        "openJiuwen/test-sync", 9
    )


def test_lane_key_unmapped_gitcode(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "s.json")
    event = IssueOpened(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_issue_number=9,
        gitcode_issue_id="1",
        title="t",
        body="b",
        html_url="https://gitcode.com/x",
        delivery_id="d1",
    )
    # GitCode events always use the pair lane so create/update stay serial.
    assert resolve_gitcode_lane_key(store, event) == canonical_pair_key(
        "openJiuwen/test-sync", 9
    )


def test_queue_try_submit_capacity() -> None:
    q = IssueSyncQueue(max_concurrent=1, queue_max_size=1)
    release = threading.Event()
    started = threading.Event()

    def block() -> None:
        started.set()
        release.wait(timeout=2)

    assert q.try_submit("a", block) is True
    started.wait(timeout=2)
    assert q.try_submit("b", lambda: None) is False
    release.set()
    time.sleep(0.1)


def test_webhook_returns_202_quickly(tmp_path: Path) -> None:
    reset_state_stores()
    cfg = _config(tmp_path)
    store = StateStore(cfg.state_file)
    started = threading.Event()
    release = threading.Event()

    class SlowProcessor:
        def process(self, event: Any) -> str:
            started.set()
            release.wait(timeout=2)
            if event.delivery_id:
                store.mark_delivery(event.delivery_id)
            store.save_if_dirty()
            return "created"

    server = start_server(cfg, store, SlowProcessor(), None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        payload = {
            "object_kind": "issue",
            "event_type": "issue",
            "object_attributes": {
                "action": "open",
                "iid": 42,
                "id": 4200,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/42",
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
        body = json.dumps(payload).encode("utf-8")
        t0 = time.monotonic()
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST",
            "/gitcode/webhook",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-GitCode-Token": "secret",
                "X-GitCode-Delivery": "del-async-1",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        elapsed = time.monotonic() - t0
        assert resp.status == 202, raw
        data = json.loads(raw)
        assert data["action"] == "accepted"
        assert elapsed < 0.5
        started.wait(timeout=2)
        assert started.is_set()
        release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not store.seen_delivery("del-async-1"):
            time.sleep(0.05)
        assert store.seen_delivery("del-async-1")
        assert store.pending_count() == 0
    finally:
        release.set()
        server.shutdown()
        thread.join(timeout=2)


def test_durable_only_pending_drains_after_capacity_frees(tmp_path: Path) -> None:
    """Queue-full accept must release delivery claim so drain can retry later."""
    reset_state_stores()
    cfg = _config(tmp_path, webhook_max_concurrent=1, webhook_queue_max_size=1)
    store = StateStore(cfg.state_file)
    first_started = threading.Event()
    first_release = threading.Event()
    seen: list[str] = []
    lock = threading.Lock()

    class GateProcessor:
        def process(self, event: Any) -> str:
            delivery = event.delivery_id or ""
            with lock:
                is_first = len(seen) == 0
                seen.append(delivery)
            if is_first:
                first_started.set()
                first_release.wait(timeout=3)
            if delivery:
                store.mark_delivery(delivery)
            store.save_if_dirty()
            return "created"

    server = start_server(cfg, store, GateProcessor(), None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _post(delivery: str, iid: int) -> dict[str, Any]:
        payload = {
            "object_kind": "issue",
            "event_type": "issue",
            "object_attributes": {
                "action": "open",
                "iid": iid,
                "id": iid * 100,
                "title": "hello",
                "description": "body",
                "url": f"https://gitcode.com/openJiuwen/test-sync/issues/{iid}",
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
        body = json.dumps(payload).encode("utf-8")
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST",
            "/gitcode/webhook",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-GitCode-Token": "secret",
                "X-GitCode-Delivery": delivery,
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        assert resp.status == 202, raw
        return json.loads(raw)

    try:
        port = server.server_address[1]
        first = _post("del-cap-1", 1)
        assert first.get("scheduled") is True
        assert first_started.wait(timeout=2)

        second = _post("del-cap-2", 2)
        assert second.get("scheduled") is False
        assert store.pending_count() >= 1

        first_release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if store.seen_delivery("del-cap-1") and store.seen_delivery("del-cap-2"):
                break
            time.sleep(0.05)
        assert store.seen_delivery("del-cap-1")
        assert store.seen_delivery("del-cap-2")
        assert store.pending_count() == 0
    finally:
        first_release.set()
        server.shutdown()
        thread.join(timeout=2)


def test_unmapped_gitcode_webhook_skipped_without_pending(tmp_path: Path) -> None:
    """Repos not in BOT_MIRROR_MAP must not create durable pendings."""
    reset_state_stores()
    from shared.config.mirror_map import MirrorMap, MirrorTarget

    cfg = _config(
        tmp_path,
        mirror_map=MirrorMap(
            entries={
                "openJiuwen-ai/other": MirrorTarget("openJiuwen", "other"),
            }
        ),
    )
    store = StateStore(cfg.state_file)

    class Boom:
        def process(self, event: Any) -> str:
            raise AssertionError("must not process unmapped webhook")

    server = start_server(cfg, store, Boom(), None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        payload = {
            "object_kind": "issue",
            "event_type": "issue",
            "object_attributes": {
                "action": "open",
                "iid": 1,
                "id": 100,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/1",
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
        body = json.dumps(payload).encode("utf-8")
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST",
            "/gitcode/webhook",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-GitCode-Token": "secret",
                "X-GitCode-Delivery": "del-unmapped-1",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        assert resp.status == 202, raw
        data = json.loads(raw)
        assert data["action"] == "skipped"
        assert data.get("reason") == "unmapped"
        assert store.pending_count() == 0
        assert store.seen_delivery("del-unmapped-1") is False
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_deferred_retries_with_backoff_not_hot_loop(tmp_path: Path) -> None:
    reset_state_stores()
    cfg = _config(
        tmp_path,
        deferred_retry_base_seconds=0.2,
        deferred_retry_max_seconds=0.2,
    )
    store = StateStore(cfg.state_file)
    calls: list[float] = []

    class AlwaysDefer:
        def process(self, event: Any) -> str:
            calls.append(time.monotonic())
            return "deferred"

    server = start_server(cfg, store, AlwaysDefer(), None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        payload = {
            "object_kind": "issue",
            "event_type": "issue",
            "object_attributes": {
                "action": "open",
                "iid": 9,
                "id": 900,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/9",
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
        body = json.dumps(payload).encode("utf-8")
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST",
            "/gitcode/webhook",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-GitCode-Token": "secret",
                "X-GitCode-Delivery": "del-defer-hot",
            },
        )
        resp = conn.getresponse()
        assert resp.status == 202, resp.read()
        resp.read()
        time.sleep(0.55)
        # ~1 immediate + retries every ~0.2s → a handful, not a hot spin.
        assert 2 <= len(calls) <= 6, calls
        assert store.seen_delivery("del-defer-hot") is False
        assert store.pending_count() == 1
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_deferred_abandons_after_max_attempts(tmp_path: Path) -> None:
    reset_state_stores()
    cfg = _config(
        tmp_path,
        deferred_retry_base_seconds=0.05,
        deferred_retry_max_seconds=0.05,
        deferred_retry_max_attempts=1,
    )
    store = StateStore(cfg.state_file)

    class AlwaysDefer:
        def process(self, event: Any) -> str:
            return "deferred"

    server = start_server(cfg, store, AlwaysDefer(), None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        payload = {
            "object_kind": "issue",
            "event_type": "issue",
            "object_attributes": {
                "action": "open",
                "iid": 11,
                "id": 1100,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/11",
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
        body = json.dumps(payload).encode("utf-8")
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST",
            "/gitcode/webhook",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "X-GitCode-Token": "secret",
                "X-GitCode-Delivery": "del-defer-max",
            },
        )
        resp = conn.getresponse()
        assert resp.status == 202, resp.read()
        resp.read()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and store.pending_count() > 0:
            time.sleep(0.05)
        assert store.pending_count() == 0
        # Abandoned without consuming delivery so a later redelivery can retry.
        assert store.seen_delivery("del-defer-max") is False
    finally:
        server.shutdown()
        thread.join(timeout=2)
