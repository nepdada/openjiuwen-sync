"""GitHub webhook payload parsing and signature verification."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Optional

from bot1_pr_mirror.models.events import PullRequestEvent, parse_pull_request_event


def verify_github_signature(
    body: bytes,
    *,
    signature_header: str,
    secret: str,
) -> bool:
    if not secret:
        return True
    if not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, provided)


def parse_webhook_request(
    body: bytes,
    *,
    event_name: str,
    delivery_id: str = "",
    signature_header: str = "",
    secret: str = "",
) -> Optional[PullRequestEvent]:
    if event_name != "pull_request":
        return None
    if secret and not verify_github_signature(body, signature_header=signature_header, secret=secret):
        raise ValueError("invalid GitHub webhook signature")
    payload: dict[str, Any] = json.loads(body.decode("utf-8"))
    return parse_pull_request_event(payload, delivery_id=delivery_id)
