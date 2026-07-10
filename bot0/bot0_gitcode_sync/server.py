"""HTTP server for GitCode merge webhooks."""

from __future__ import annotations

import json
import os
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.models.events import MergeEvent
from bot0_gitcode_sync.webhook import parse_webhook_request
from shared.logging.console import log

_inflight_lock = threading.Lock()
_inflight_deliveries: set[str] = set()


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
    ) -> None:
        self._handler_factory = handler_factory
        self._host = host
        self._port = port
        self._secret = webhook_secret
        self._httpd: Optional[ThreadingHTTPServer] = None

    def serve_forever(self) -> None:
        secret = self._secret
        handler_factory = self._handler_factory

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.rstrip("/") in {"", "/health", "/healthz"}:
                    self._json(
                        200,
                        {
                            "status": "ok",
                            "service": "bot0-gitcode-sync",
                            "mode": "webhook",
                            "build": os.getenv("BOT0_BUILD_ID", "unknown"),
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
                path = self.path.rstrip("/")
                if path not in {"/webhook", "/gitcode/webhook", "/gitcode-studio/webhook"}:
                    self._json(404, {"error": "not found"})
                    return

                length = int(self.headers.get("Content-Length", "0"))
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

                def _run_async(merge_event: MergeEvent) -> None:
                    try:
                        with handler_factory() as handler:
                            result = handler.handle(merge_event)
                        log(
                            "bot0",
                            f"webhook done dedup={merge_event.dedup_key} "
                            f"reason={result.reason} skipped={result.skipped}",
                        )
                    except Exception:
                        log(
                            "bot0",
                            f"webhook handler failed dedup={merge_event.dedup_key}\n"
                            f"{traceback.format_exc()}",
                        )
                    finally:
                        _release_delivery(merge_event.delivery_id or merge_event.dedup_key)

                threading.Thread(
                    target=_run_async,
                    args=(event,),
                    daemon=True,
                ).start()
                self._json(
                    202,
                    {
                        "status": "accepted",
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
        print(f"[bot0] listening on http://{self._host}:{self._port}/webhook", flush=True)
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
