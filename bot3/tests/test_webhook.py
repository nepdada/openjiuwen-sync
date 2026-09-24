from __future__ import annotations

import json
import hashlib
import hmac
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from bot3_issue_sync.server import start_server
from bot3_issue_sync.state import StateStore
from bot3_issue_sync.webhook import (
    verify_github_signature,
    verify_gitcode_webhook_secret,
)


def _request(server, method: str, path: str, body: bytes = b"", headers=None):
    request = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=body if method == "POST" else None,
        headers=headers or {},
        method=method,
    )
    with urlopen(request, timeout=2) as response:
        return response.status, json.loads(response.read())


class _Processor:
    def __init__(self) -> None:
        self.events = []

    def process(self, event) -> str:
        self.events.append(event)
        return "created"


@pytest.fixture
def running_server(tmp_path: Path):
    processor = _Processor()
    config = SimpleNamespace(
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        enable_gitcode_to_github_sync=True,
        webhook_max_concurrent=4,
        webhook_queue_max_size=50,
        pending_drain_interval_seconds=0,
    )
    store = StateStore(tmp_path / "state.json")
    server = start_server(config, store, processor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, processor, store
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_verify_gitcode_webhook_secret_allows_empty_secret() -> None:
    assert verify_gitcode_webhook_secret(header_token="", secret="")


def test_verify_gitcode_webhook_secret_requires_matching_token() -> None:
    assert verify_gitcode_webhook_secret(header_token="shared-secret", secret="shared-secret")
    assert not verify_gitcode_webhook_secret(header_token="wrong", secret="shared-secret")


def test_verify_github_signature_requires_valid_sha256_digest() -> None:
    body = b'{"action":"opened"}'
    secret = "shared-secret"
    signature = "sha256=" + hmac.new(
        secret.encode(), body, hashlib.sha256
    ).hexdigest()

    assert verify_github_signature(body, signature_header=signature, secret=secret)
    assert not verify_github_signature(
        body, signature_header="sha256=invalid", secret=secret
    )
    assert not verify_github_signature(body, signature_header="", secret=secret)


def test_unsupported_webhook_returns_skipped_without_processing(running_server) -> None:
    server, processor, _store = running_server

    status, payload = _request(
        server,
        "POST",
        "/studio/gitcode/webhook",
        json.dumps({"action": "labeled"}).encode(),
        {"Content-Type": "application/json"},
    )

    assert status == 200
    assert payload == {"ok": False, "action": "skipped"}
    assert processor.events == []


def test_gitcode_webhook_is_disabled_before_processing(tmp_path: Path) -> None:
    processor = _Processor()
    config = SimpleNamespace(
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        enable_gitcode_to_github_sync=False,
        webhook_max_concurrent=2,
        webhook_queue_max_size=10,
        pending_drain_interval_seconds=0,
    )
    store = StateStore(tmp_path / "state.json")
    server = start_server(config, store, processor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, payload = _request(
            server,
            "POST",
            "/gitcode/webhook",
            json.dumps({"action": "open"}).encode(),
            {"Content-Type": "application/json"},
        )
        assert status == 200
        assert payload == {
            "ok": True,
            "source": "gitcode",
            "action": "skipped",
            "reason": "gitcode_to_github_sync_disabled",
        }
        assert processor.events == []
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_healthz_returns_ok(running_server) -> None:
    server, _processor, _store = running_server

    status, payload = _request(server, "GET", "/healthz")

    assert status == 200
    assert payload["ok"] is True
    assert "webhook_max_concurrent" in payload
    assert "local_pending_webhooks" in payload
    assert "inflight_scheduled" in payload


def test_prefixed_health_paths_return_ok(running_server) -> None:
    server, _processor, _store = running_server

    for path in ("/bot3/healthz", "/bot3/health", "/studio/healthz"):
        status, payload = _request(server, "GET", path)
        assert status == 200
        assert payload["ok"] is True


def test_bad_webhook_secret_returns_unauthorized(tmp_path: Path) -> None:
    processor = _Processor()
    config = SimpleNamespace(
        host="127.0.0.1",
        port=0,
        webhook_secret="shared-secret",
        enable_gitcode_to_github_sync=True,
        webhook_max_concurrent=2,
        webhook_queue_max_size=10,
        pending_drain_interval_seconds=0,
    )
    store = StateStore(tmp_path / "state.json")
    server = start_server(config, store, processor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/gitcode/webhook",
            data=b"{}",
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 401
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def test_github_webhook_verifies_signature_and_dispatches_reverse_processor(
    tmp_path: Path,
) -> None:
    reverse_processor = _Processor()
    secret = "github-secret"
    config = SimpleNamespace(
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        github_webhook_secret=secret,
        webhook_max_concurrent=2,
        webhook_queue_max_size=10,
        pending_drain_interval_seconds=0,
    )
    store = StateStore(tmp_path / "state.json")
    server = start_server(config, store, _Processor(), reverse_processor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    body = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": "gh/repo"},
            "issue": {
                "number": 7,
                "title": "Title",
                "body": "Body",
                "html_url": "https://github.com/gh/repo/issues/7",
                "state": "open",
            },
            "sender": {"login": "alice"},
        }
    ).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    try:
        bad_request = Request(
            f"http://127.0.0.1:{server.server_port}/github/webhook",
            data=body,
            headers={"X-GitHub-Event": "issues", "X-Hub-Signature-256": "sha256=bad"},
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(bad_request, timeout=2)
        assert error.value.code == 401
        assert reverse_processor.events == []

        status, payload = _request(
            server,
            "POST",
            "/github/webhook",
            body,
            {
                "Content-Type": "application/json",
                "X-GitHub-Event": "issues",
                "X-Hub-Signature-256": signature,
            },
        )
        assert status == 202
        assert payload["action"] == "accepted"
        deadline = time.time() + 2
        while time.time() < deadline and not reverse_processor.events:
            time.sleep(0.05)
        assert reverse_processor.events[0].github_repo == "gh/repo"
        assert reverse_processor.events[0].github_issue_number == 7
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
