"""Tests for bot0 webhook server concurrency and body limits."""

from __future__ import annotations

import json
import threading
import time
from http.client import HTTPConnection
from pathlib import Path

from bot0_gitcode_sync.models.result import SyncResult
from bot0_gitcode_sync.repo_queue import reset_repo_merge_queue
from bot0_gitcode_sync.server import MAX_WEBHOOK_BODY_BYTES, WebhookServer

FIXTURES = Path(__file__).parent / "fixtures"


def _merged_payload(*, repo: str = "test-sync", mr_id: int = 123) -> dict:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["project"]["path_with_namespace"] = f"openJiuwen/{repo}"
    payload["object_attributes"]["iid"] = mr_id
    return payload


def _wait_httpd(server: WebhookServer) -> tuple[str, int]:
    for _ in range(50):
        if server._httpd is not None:
            break
        time.sleep(0.02)
    assert server._httpd is not None
    return server._httpd.server_address


def test_webhook_rejects_oversized_body() -> None:
    reset_repo_merge_queue()

    class Handler:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def handle(self, event):
            raise AssertionError("handler must not run for oversized body")

    server = WebhookServer(
        lambda: Handler(),
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        max_body_bytes=64,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = _wait_httpd(server)
        body = b"x" * 65
        conn = HTTPConnection(host, port, timeout=2)
        conn.request(
            "POST",
            "/webhook",
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        response = conn.getresponse()
        data = json.loads(response.read().decode("utf-8"))
        assert response.status == 413
        assert data["error"] == "payload too large"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_webhook_max_concurrent_serializes_across_repos() -> None:
    reset_repo_merge_queue()
    started = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    lock = threading.Lock()
    handle_count = {"n": 0}

    class BlockingHandler:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def handle(self, event) -> SyncResult:
            with lock:
                handle_count["n"] += 1
                count = handle_count["n"]
            if count == 1:
                started.set()
                release.wait(timeout=2)
            else:
                second_started.set()
            return SyncResult(
                skipped=False,
                reason="synced",
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                target_branch=event.target_branch,
                merge_commit_sha=event.merge_commit_sha,
                dedup_key=event.dedup_key,
            )

    server = WebhookServer(
        lambda: BlockingHandler(),
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        max_concurrent=1,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = _wait_httpd(server)

        def _post(repo: str, mr_id: int, delivery: str) -> int:
            payload = _merged_payload(repo=repo, mr_id=mr_id)
            body = json.dumps(payload)
            conn = HTTPConnection(host, port, timeout=2)
            conn.request(
                "POST",
                "/webhook",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Gitcode-Delivery": delivery,
                },
            )
            response = conn.getresponse()
            response.read()
            return response.status

        assert _post("repo-a", 1, "d1") == 202
        assert started.wait(timeout=1)
        assert _post("repo-b", 2, "d2") == 202
        # Second repo is accepted but must wait for the global slot.
        assert second_started.wait(timeout=0.2) is False
        release.set()
        assert second_started.wait(timeout=2)
    finally:
        release.set()
        server.shutdown()
        thread.join(timeout=2)


def test_max_webhook_body_bytes_matches_bot2() -> None:
    assert MAX_WEBHOOK_BODY_BYTES == 2 * 1024 * 1024
