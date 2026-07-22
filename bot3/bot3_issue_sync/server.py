"""HTTP entrypoint for GitCode issue webhooks."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from shared.logging.console import log

from .events import parse_gitcode_webhook
from .github_events import parse_github_webhook
from .webhook import verify_github_signature, verify_gitcode_webhook_secret

_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024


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
    if normalized.endswith("/github/webhook"):
        return "github"
    return None


def start_server(
    config: Any, store: Any, processor: Any, reverse_processor: Any | None = None
) -> ThreadingHTTPServer:
    """Create the Bot3 HTTP server; callers own its serve/shutdown lifecycle."""
    del store

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if _path_kind(self.path) == "health":
                self._write_json({"ok": True, "service": "bot3-issue-sync"})
                return
            self._write_json({"ok": False, "action": "not_found"}, status=404)

        def do_POST(self) -> None:
            kind = _path_kind(self.path)
            if kind not in {"gitcode", "github"}:
                self._write_json({"ok": False, "action": "not_found"}, status=404)
                return

            body = self._read_body()
            if body is None:
                return
            if kind == "github":
                signature = self.headers.get("X-Hub-Signature-256", "")
                if not verify_github_signature(
                    body,
                    signature_header=signature,
                    secret=getattr(config, "github_webhook_secret", ""),
                ):
                    self._write_json({"ok": False, "action": "unauthorized"}, status=401)
                    return
                self._process_github_webhook(body)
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

            event = parse_gitcode_webhook(payload, headers=dict(self.headers.items()))
            if event is None:
                kind = str(payload.get("object_kind") or payload.get("event_type") or "")
                attrs = payload.get("object_attributes")
                nested_action = ""
                noteable = ""
                if isinstance(attrs, dict):
                    nested_action = str(attrs.get("action") or "")
                    noteable = str(attrs.get("noteable_type") or "")
                top_action = str(payload.get("action") or "")
                # MR/Commit notes are expected noise on shared GitCode webhooks.
                if kind.lower() == "note" and (
                    noteable.lower() in {"mergerequest", "merge_request", "commit"}
                    or ("merge_request" in payload and "issue" not in payload)
                ):
                    log(
                        "bot3",
                        "action=skipped non-issue note "
                        f"noteable_type={noteable!r} action={top_action or nested_action!r}",
                    )
                else:
                    log(
                        "bot3",
                        "action=skipped webhook malformed or unsupported "
                        f"object_kind={kind!r} action={top_action or nested_action!r} "
                        f"noteable_type={noteable!r} keys={sorted(payload.keys())}",
                    )
                self._write_json({"ok": False, "action": "skipped"})
                return
            try:
                action = processor.process(event)
            except Exception as exc:  # noqa: BLE001 - keep webhook thread alive
                log("bot3", f"action=skipped webhook processing error={exc}")
                action = "skipped"
            self._write_json({"ok": action != "skipped", "action": action})

        def _process_github_webhook(self, body: bytes) -> None:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if not isinstance(payload, dict):
                self._write_json({"ok": False, "action": "skipped"})
                return
            event_name = self.headers.get("X-GitHub-Event", "")
            event = parse_github_webhook(
                event_name, payload, headers=dict(self.headers.items())
            )
            if event is None:
                self._write_json({"ok": False, "action": "skipped"})
                return
            if reverse_processor is None:
                log("bot3", "action=reverse_disabled GitHub webhook received")
                self._write_json({"ok": False, "action": "reverse_disabled"})
                return
            try:
                action = reverse_processor.process(event)
            except Exception as exc:  # noqa: BLE001 - keep webhook thread alive
                log("bot3", f"action=skipped GitHub webhook processing error={exc}")
                action = "skipped"
            self._write_json({"ok": action != "skipped", "action": action})

        def _read_body(self) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_WEBHOOK_BODY_BYTES:
                self._write_json(
                    {"ok": False, "action": "skipped"}, status=413
                )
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
    log("bot3", f"webhook server listening on {config.host}:{server.server_port}")
    return server
