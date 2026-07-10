import json
import threading
import time
from http.client import HTTPConnection
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import ProcessResult
from bot1_pr_mirror.server import WebhookServer


def _slow_handler_factory():
    done = threading.Event()

    class SlowHandler:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def handle(self, event: PullRequestEvent) -> ProcessResult:
            time.sleep(0.3)
            done.set()
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=False,
                reason="synced",
            )

    SlowHandler._done = done
    return SlowHandler


def test_webhook_after_handle_hook_runs() -> None:
    seen: list[str] = []

    class Handler:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def handle(self, event: PullRequestEvent) -> ProcessResult:
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=False,
                reason="queued",
            )

    def after_handle(event: PullRequestEvent, result: ProcessResult) -> None:
        seen.append(f"{event.state_key}:{result.reason}")

    server = WebhookServer(
        lambda: Handler(),
        host="127.0.0.1",
        port=0,
        webhook_secret="",
        after_handle=after_handle,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if server._httpd is not None:
                break
            time.sleep(0.02)
        host, port = server._httpd.server_address
        payload = {
            "action": "opened",
            "pull_request": {
                "number": 1,
                "title": "t",
                "html_url": "https://github.com/a/b/pull/1",
                "merged": False,
                "head": {"sha": "abc123def4567890abcdef1234567890abcdef12", "ref": "f"},
                "base": {
                    "ref": "main",
                    "sha": "1111111111111111111111111111111111111111",
                },
            },
            "repository": {"full_name": "a/b", "name": "b", "owner": {"login": "a"}},
        }
        conn = HTTPConnection(host, port, timeout=2)
        conn.request(
            "POST",
            "/webhook",
            body=json.dumps(payload),
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "test-after-handle",
            },
        )
        response = conn.getresponse()
        response.read()
        assert response.status == 202
        for _ in range(50):
            if seen:
                break
            time.sleep(0.02)
        assert seen == ["a/b#1:queued"]
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_webhook_returns_202_before_slow_handler_finishes() -> None:
    server = WebhookServer(_slow_handler_factory, host="127.0.0.1", port=0, webhook_secret="")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if server._httpd is not None:
                break
            time.sleep(0.02)
        assert server._httpd is not None
        host, port = server._httpd.server_address
        payload = {
            "action": "opened",
            "pull_request": {
                "number": 1,
                "title": "t",
                "html_url": "https://github.com/a/b/pull/1",
                "merged": False,
                "head": {"sha": "abc123def4567890abcdef1234567890abcdef12", "ref": "f"},
                "base": {
                    "ref": "main",
                    "sha": "1111111111111111111111111111111111111111",
                },
            },
            "repository": {"full_name": "a/b", "name": "b", "owner": {"login": "a"}},
        }
        conn = HTTPConnection(host, port, timeout=2)
        conn.request(
            "POST",
            "/webhook",
            body=json.dumps(payload),
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "test-delivery-async",
            },
        )
        response = conn.getresponse()
        body = json.loads(response.read().decode())
        elapsed = time.time()
        assert response.status == 202
        assert body["status"] == "accepted"
        assert time.time() - elapsed < 0.25
    finally:
        server.shutdown()
        thread.join(timeout=2)
