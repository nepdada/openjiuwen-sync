"""Minimal /health HTTP server for Kubernetes probes (poll mode)."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from shared.logging.console import log

SERVICE_NAME = "bot0-gitcode-sync"


class HealthServer:
    def __init__(self, *, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start_background(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self.serve_forever, name="bot0-health", daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path.rstrip("/") in {"", "/health", "/healthz"}:
                    payload = {
                        "status": "ok",
                        "service": SERVICE_NAME,
                        "mode": "poll",
                        "build": os.getenv("BOT0_BUILD_ID", "unknown"),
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

        self._httpd = ThreadingHTTPServer((self._host, self._port), Handler)
        log("bot0", f"health server listening on http://{self._host}:{self._port}/health")
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
