"""Minimal HTTP server for GitHub pull_request webhooks."""

from __future__ import annotations

import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import ProcessResult
from bot1_pr_mirror.webhook import parse_webhook_request
from shared.logging.console import log

AfterWebhookHook = Callable[[PullRequestEvent, ProcessResult], None]

_DEFAULT_WEBHOOK_MAX_CONCURRENT = 10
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


class WebhookServer:
    def __init__(
        self,
        handler_factory: Callable[[], PREventHandler],
        *,
        host: str,
        port: int,
        webhook_secret: str = "",
        after_handle: Optional[AfterWebhookHook] = None,
        max_concurrent: int = _DEFAULT_WEBHOOK_MAX_CONCURRENT,
    ) -> None:
        self._handler_factory = handler_factory
        self._host = host
        self._port = port
        self._secret = webhook_secret
        self._after_handle = after_handle
        self._max_concurrent = max(1, int(max_concurrent))
        self._worker_slots = threading.BoundedSemaphore(self._max_concurrent)
        self._httpd: Optional[ThreadingHTTPServer] = None

    def serve_forever(self) -> None:
        secret = self._secret
        handler_factory = self._handler_factory
        after_handle = self._after_handle
        worker_slots = self._worker_slots
        max_concurrent = self._max_concurrent

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.rstrip("/") in {"", "/health", "/healthz"}:
                    self._json(
                        200,
                        {
                            "status": "ok",
                            "service": "bot1-pr-mirror",
                            "mode": "webhook",
                            "build": os.getenv("BOT1_BUILD_ID", "unknown"),
                            "webhook_max_concurrent": max_concurrent,
                        },
                    )
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self) -> None:
                try:
                    self._handle_post(handler_factory, secret)
                except Exception:
                    log("bot1", f"webhook request error\n{traceback.format_exc()}")
                    self._json(500, {"error": "internal server error"})

            def _handle_post(self, handler_factory, secret: str) -> None:
                if self.path.rstrip("/") not in {"/webhook", "/github/webhook"}:
                    self._json(404, {"error": "not found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                event_name = self.headers.get("X-GitHub-Event", "")
                delivery_id = self.headers.get("X-GitHub-Delivery", "")
                signature = self.headers.get("X-Hub-Signature-256", "")
                try:
                    event = parse_webhook_request(
                        body,
                        event_name=event_name,
                        delivery_id=delivery_id,
                        signature_header=signature,
                        secret=secret,
                    )
                except ValueError as exc:
                    self._json(401 if "signature" in str(exc) else 400, {"error": str(exc)})
                    return

                if event is None:
                    self._json(202, {"status": "ignored", "event": event_name})
                    return

                if not _claim_delivery(event.delivery_id):
                    self._json(
                        202,
                        {
                            "status": "accepted",
                            "reason": "already_processing",
                            "delivery_id": event.delivery_id,
                        },
                    )
                    return

                if not worker_slots.acquire(blocking=False):
                    _release_delivery(event.delivery_id)
                    log(
                        "bot1",
                        f"webhook concurrency limit reached "
                        f"max={max_concurrent} delivery={event.delivery_id}",
                    )
                    self._json(
                        503,
                        {
                            "status": "rejected",
                            "reason": "concurrency_limit",
                            "max_concurrent": max_concurrent,
                            "delivery_id": event.delivery_id,
                        },
                        extra_headers={"Retry-After": "30"},
                    )
                    return

                def _run_async(pr_event: PullRequestEvent) -> None:
                    try:
                        with handler_factory() as handler:
                            result = handler.handle(pr_event)
                        log(
                            "bot1",
                            f"webhook done delivery={pr_event.delivery_id} "
                            f"reason={result.reason} skipped={result.skipped}",
                        )
                        if after_handle is not None:
                            after_handle(pr_event, result)
                    except Exception:
                        log(
                            "bot1",
                            f"webhook handler failed delivery={pr_event.delivery_id}\n"
                            f"{traceback.format_exc()}",
                        )
                    finally:
                        _release_delivery(pr_event.delivery_id)
                        worker_slots.release()

                threading.Thread(target=_run_async, args=(event,), daemon=True).start()
                # GitHub expects a 2xx within ~10s; git push / MR sync may take minutes.
                self._json(
                    202,
                    {
                        "status": "accepted",
                        "delivery_id": event.delivery_id,
                        "action": event.action,
                        "state_key": event.state_key,
                    },
                )

            def _json(
                self,
                status: int,
                payload: dict,
                *,
                extra_headers: Optional[dict[str, str]] = None,
            ) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                if extra_headers:
                    for key, value in extra_headers.items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer((self._host, self._port), _Handler)
        print(
            f"[bot1] listening on http://{self._host}:{self._port}/webhook "
            f"(max_concurrent={max_concurrent})",
            flush=True,
        )
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()


def _result_to_dict(result: ProcessResult) -> dict:
    return {
        "status": "ok",
        "skipped": result.skipped,
        "reason": result.reason,
        "action": result.action,
        "state_key": result.state_key,
        "head_sha": result.head_sha,
        "mirror_branch": result.mirror_branch,
        "gitcode_pr_number": result.gitcode_pr_number,
        "ci_triggered": result.ci_triggered,
    }
