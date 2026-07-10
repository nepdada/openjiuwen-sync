"""GitCode webhook entry point (future).

Polling is the primary mode. This module reserves the HTTP surface for
push-driven scans when GitCode webhooks become available.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Optional

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from shared.logging.console import log


class WebhookServer:
    def __init__(
        self,
        processor_factory: Callable[[], CIResultProcessor],
        *,
        host: str,
        port: int,
        webhook_secret: str = "",
    ) -> None:
        self._processor_factory = processor_factory
        self._host = host
        self._port = port
        self._secret = webhook_secret
        self._httpd: Optional[HTTPServer] = None

    def serve_forever(self) -> None:
        factory = self._processor_factory

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.rstrip("/") in {"", "/health", "/healthz"}:
                    payload = {
                        "status": "ok",
                        "service": "bot2-ci-writeback",
                        "mode": "webhook",
                    }
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                log("bot2", f"webhook received path={self.path} bytes={len(body)}")
                with factory() as processor:
                    outcomes = processor.run_once()
                payload = [item.to_audit_dict() for item in outcomes]
                response = json.dumps({"ok": True, "outcomes": payload}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, format: str, *args: object) -> None:
                return

        self._httpd = HTTPServer((self._host, self._port), Handler)
        log("bot2", f"webhook server listening on {self._host}:{self._port}")
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()


def start_webhook_server(config: Bot2Config, store: StateStore) -> WebhookServer:
    def factory() -> CIResultProcessor:
        return CIResultProcessor(config, store)

    return WebhookServer(
        factory,
        host=config.listen_host,
        port=config.listen_port,
        webhook_secret=config.webhook_secret,
    )
