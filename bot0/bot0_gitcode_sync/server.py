"""HTTP server for GitCode merge webhooks."""

from __future__ import annotations

import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import urlparse

from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.git_sync import GitSyncError
from bot0_gitcode_sync.models.events import BranchPushEvent
from bot0_gitcode_sync.repo_queue import enqueue_repo_merge
from bot0_gitcode_sync.webhook import parse_webhook_request
from shared.logging.console import log
from shared.logging.notify import send_notification

_DEFAULT_WEBHOOK_MAX_CONCURRENT = 10
MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024

_inflight_lock = threading.Lock()
_inflight_deliveries: set[str] = set()


def normalize_request_path(path: str) -> str:
    return urlparse(path).path.rstrip("/") or "/"


def is_health_path(path: str) -> bool:
    """Accept ``/health`` and prefixed forms like ``/bot0/health``."""
    normalized = normalize_request_path(path)
    return (
        normalized in {"/", "/health", "/healthz"}
        or normalized.endswith("/health")
        or normalized.endswith("/healthz")
    )


def is_gitcode_webhook_path(path: str) -> bool:
    """Accept bare and path-prefixed GitCode webhook URLs.

    Canonical shared-host paths: ``/bot0/gitcode/webhook``, ``/bot0-studio/gitcode/webhook``.
    Legacy aliases kept for cutover: ``/webhook``, ``/gitcode/webhook``, ``/gitcode-studio/webhook``.
    """
    normalized = normalize_request_path(path)
    return (
        normalized == "/webhook"
        or normalized.endswith("/gitcode/webhook")
        or normalized.endswith("/gitcode-studio/webhook")
    )


def _claim_delivery(delivery_id: str) -> bool:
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


class WebhookServer:
    def __init__(
        self,
        handler_factory: Callable[[], MergeEventHandler],
        *,
        host: str,
        port: int,
        webhook_secret: str = "",
        max_concurrent: int = _DEFAULT_WEBHOOK_MAX_CONCURRENT,
        max_body_bytes: int = MAX_WEBHOOK_BODY_BYTES,
    ) -> None:
        self._handler_factory = handler_factory
        self._host = host
        self._port = port
        self._secret = webhook_secret
        self._max_concurrent = max(1, int(max_concurrent))
        self._max_body_bytes = max(1, int(max_body_bytes))
        self._worker_slots = threading.BoundedSemaphore(self._max_concurrent)
        self._httpd: Optional[ThreadingHTTPServer] = None

    def serve_forever(self) -> None:
        secret = self._secret
        handler_factory = self._handler_factory
        worker_slots = self._worker_slots
        max_concurrent = self._max_concurrent
        max_body_bytes = self._max_body_bytes

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if is_health_path(self.path):
                    self._json(
                        200,
                        {
                            "status": "ok",
                            "service": "bot0-gitcode-sync",
                            "mode": "webhook",
                            "build": os.getenv("BOT0_BUILD_ID", "unknown"),
                            "webhook_max_concurrent": max_concurrent,
                            "webhook_max_body_bytes": max_body_bytes,
                        },
                    )
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self) -> None:
                try:
                    self._handle_post(handler_factory, secret)
                except Exception:
                    log("bot0", f"webhook request error\n{traceback.format_exc()}")
                    self._json(500, {"error": "internal server error"})

            def _handle_post(self, handler_factory, secret: str) -> None:
                path = normalize_request_path(self.path)
                if not is_gitcode_webhook_path(path):
                    self._json(404, {"error": "not found"})
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    length = -1
                if length < 0 or length > max_body_bytes:
                    log(
                        "bot0",
                        f"webhook body rejected path={path} "
                        f"content_length={self.headers.get('Content-Length')!r} "
                        f"limit={max_body_bytes}",
                    )
                    self._json(413, {"error": "payload too large"})
                    return

                body = self.rfile.read(length)
                delivery_id = (
                    self.headers.get("X-Gitcode-Delivery")
                    or self.headers.get("X-GitLab-Event-UUID")
                    or self.headers.get("X-Request-Id")
                    or ""
                )
                token_header = (
                    self.headers.get("X-Gitcode-Token")
                    or self.headers.get("X-GitLab-Token")
                    or ""
                )
                signature_header = self.headers.get("X-Hub-Signature-256", "")
                content_type = self.headers.get("Content-Type", "")

                log(
                    "bot0",
                    f"webhook received path={path} bytes={len(body)} "
                    f"delivery={delivery_id or '-'} content_type={content_type or '-'}",
                )

                try:
                    event = parse_webhook_request(
                        body,
                        delivery_id=delivery_id,
                        token_header=token_header,
                        signature_header=signature_header,
                        secret=secret,
                        content_type=content_type,
                    )
                except ValueError as exc:
                    status = 401 if "invalid" in str(exc).lower() or "missing" in str(exc).lower() else 400
                    log("bot0", f"webhook rejected status={status} error={exc}")
                    self._json(status, {"error": str(exc)})
                    return

                if event is None:
                    log("bot0", f"webhook ignored path={path} delivery={delivery_id or '-'}")
                    self._json(202, {"status": "ignored"})
                    return

                if not _claim_delivery(event.delivery_id or event.dedup_key):
                    self._json(
                        202,
                        {
                            "status": "accepted",
                            "reason": "already_processing",
                            "dedup_key": event.dedup_key,
                        },
                    )
                    return

                def _work() -> None:
                    # Wait for a global slot instead of dropping work under load.
                    worker_slots.acquire()
                    try:
                        with handler_factory() as handler:
                            if hasattr(handler, "handle_event"):
                                result = handler.handle_event(event)
                            elif isinstance(event, BranchPushEvent):
                                result = handler.handle_branch_push(event)
                            else:
                                result = handler.handle(event)
                        log(
                            "bot0",
                            f"webhook done dedup={event.dedup_key} "
                            f"reason={result.reason} skipped={result.skipped}",
                        )
                    except Exception as exc:
                        if isinstance(event, BranchPushEvent):
                            context = (
                                f"repo={event.gitcode_repo_full} "
                                f"branch={event.branch} action={event.action}"
                            )
                        else:
                            context = (
                                f"repo={event.gitcode_repo_full} "
                                f"mr={event.merge_request_id}"
                            )
                        log(
                            "bot0",
                            f"webhook handler failed dedup={event.dedup_key} "
                            f"{context} "
                            f"NOT marked processed (webhook already 202; no GitCode redelivery)\n"
                            f"{traceback.format_exc()}",
                        )
                        # Git sync failures already notify from MergeEventHandler.
                        if not isinstance(exc, GitSyncError):
                            send_notification(
                                (
                                    f"Bot0 webhook handle failed.\n"
                                    f"{context}\n"
                                    f"dedup={event.dedup_key}\n"
                                    f"error={exc}\n"
                                    f"NOT marked processed; no GitCode redelivery after 202."
                                ),
                                subject="[Bot0] webhook handle failed",
                            )
                    finally:
                        _release_delivery(event.delivery_id or event.dedup_key)
                        worker_slots.release()

                enqueue_repo_merge(event.gitcode_repo_full, _work)
                if isinstance(event, BranchPushEvent):
                    self._json(
                        202,
                        {
                            "status": "accepted",
                            "kind": "branch_push",
                            "action": event.action,
                            "dedup_key": event.dedup_key,
                            "gitcode_repo": event.gitcode_repo_full,
                            "branch": event.branch,
                        },
                    )
                else:
                    self._json(
                        202,
                        {
                            "status": "accepted",
                            "kind": "merge",
                            "dedup_key": event.dedup_key,
                            "gitcode_repo": event.gitcode_repo_full,
                            "merge_request_id": event.merge_request_id,
                            "target_branch": event.target_branch,
                        },
                    )

            def _json(self, status: int, payload: dict) -> None:
                try:
                    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except BrokenPipeError:
                    return

        self._httpd = ThreadingHTTPServer((self._host, self._port), _Handler)
        print(
            f"[bot0] listening on http://{self._host}:{self._port}/webhook "
            f"(max_concurrent={max_concurrent} max_body_bytes={max_body_bytes})",
            flush=True,
        )
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
