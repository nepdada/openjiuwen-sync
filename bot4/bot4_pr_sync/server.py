"""HTTP entrypoint for GitCode open-PR webhooks."""

from __future__ import annotations

import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from shared.logging.console import log

from .events import parse_open_pr_event
from .mr_queue import MrSyncQueue
from .webhook import verify_gitcode_webhook_secret

_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024

_inflight_lock = threading.Lock()
_inflight_deliveries: set[str] = set()


def _claim_delivery(delivery_id: str) -> bool:
    """Return False if this delivery is already being processed."""
    if not delivery_id:
        return True
    with _inflight_lock:
        if delivery_id in _inflight_deliveries:
            return False
        _inflight_deliveries.add(delivery_id)
        return True


def _release_delivery(delivery_id: str) -> None:
    if not delivery_id:
        return
    with _inflight_lock:
        _inflight_deliveries.discard(delivery_id)


def _path_kind(path: str) -> str | None:
    normalized = urlparse(path).path.rstrip("/") or "/"
    if (
        normalized in {"/healthz", "/health"}
        or normalized.endswith("/healthz")
        or normalized.endswith("/health")
    ):
        return "health"
    if normalized.endswith("/gitcode/webhook"):
        return "gitcode"
    return None


def start_server(
    config: Any,
    processor: Any,
    *,
    queue: MrSyncQueue | None = None,
) -> ThreadingHTTPServer:
    """Create the Bot4 HTTP server; callers own its serve/shutdown lifecycle.

    GitCode webhook retries are unreliable, so over-capacity events are never
    rejected: they are accepted with 202 and queued on the per-MR lane. Global
    concurrency is capped inside ``MrSyncQueue`` (work waits for a slot).
    """
    max_concurrent = max(1, int(getattr(config, "webhook_max_concurrent", 10) or 10))
    mr_queue = queue or MrSyncQueue(max_concurrent=max_concurrent)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if _path_kind(self.path) == "health":
                self._write_json(
                    {
                        "ok": True,
                        "service": "bot4-pr-sync",
                        "webhook_max_concurrent": mr_queue.max_concurrent,
                    }
                )
                return
            self._write_json({"ok": False, "action": "not_found"}, status=404)

        def do_POST(self) -> None:
            if _path_kind(self.path) != "gitcode":
                self._write_json({"ok": False, "action": "not_found"}, status=404)
                return

            body = self._read_body()
            if body is None:
                return

            token = self.headers.get("X-GitCode-Token") or self.headers.get(
                "X-Gitlab-Token", ""
            )
            if not verify_gitcode_webhook_secret(
                header_token=token, secret=config.webhook_secret
            ):
                self._write_json({"ok": False, "action": "unauthorized"}, status=401)
                return

            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if not isinstance(payload, dict):
                self._write_json({"ok": False, "action": "skipped"})
                return

            skip_reasons: list[str] = []
            event = parse_open_pr_event(
                payload,
                headers=dict(self.headers.items()),
                reason_out=skip_reasons,
            )
            if event is None:
                kind = str(payload.get("object_kind") or payload.get("event_type") or "")
                attrs = (
                    payload.get("object_attributes")
                    or payload.get("pull_request")
                    or payload.get("merge_request")
                    or {}
                )
                nested_action = ""
                nested_iid = ""
                if isinstance(attrs, dict):
                    nested_action = str(attrs.get("action") or "")
                    nested_iid = str(
                        attrs.get("iid") or attrs.get("number") or attrs.get("id") or ""
                    )
                top_action = str(payload.get("action") or "")
                reason = skip_reasons[0] if skip_reasons else "unknown"
                log(
                    "bot4",
                    "action=skipped webhook unsupported "
                    f"object_kind={kind!r} action={top_action or nested_action!r} "
                    f"iid={nested_iid!r} reason={reason!r} "
                    f"keys={sorted(payload.keys())}",
                )
                self._write_json({"ok": False, "action": "skipped"})
                return

            if not _claim_delivery(event.delivery_id):
                self._write_json(
                    {
                        "ok": True,
                        "action": "already_processing",
                        "delivery_id": event.delivery_id,
                    },
                    status=202,
                )
                return

            def _run_async() -> None:
                try:
                    action = processor.process(event)
                    log(
                        "bot4",
                        f"webhook done delivery={event.delivery_id} "
                        f"action={action} state_key={event.state_key}",
                    )
                except Exception:
                    log(
                        "bot4",
                        f"webhook handler failed delivery={event.delivery_id}\n"
                        f"{traceback.format_exc()}",
                    )
                finally:
                    _release_delivery(event.delivery_id)

            # Per-MR serialization + global concurrency cap; never drop events.
            mr_queue.submit(event.state_key, _run_async)
            self._write_json(
                {
                    "ok": True,
                    "action": "accepted",
                    "delivery_id": event.delivery_id,
                    "state_key": event.state_key,
                },
                status=202,
            )

        def _read_body(self) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_WEBHOOK_BODY_BYTES:
                self._write_json({"ok": False, "action": "skipped"}, status=413)
                return None
            return self.rfile.read(length)

        def _write_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
            try:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except _CLIENT_DISCONNECT_ERRORS:
                return

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer((config.host, config.port), Handler)
    log(
        "bot4",
        f"webhook server listening on {config.host}:{server.server_port} "
        f"(max_concurrent={mr_queue.max_concurrent})",
    )
    return server
