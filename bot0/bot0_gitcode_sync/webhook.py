"""GitCode merge webhook parsing and verification."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Optional
from urllib.parse import parse_qs

from bot0_gitcode_sync.models.events import (
    BranchPushEvent,
    MergeEvent,
    parse_merge_event,
    parse_push_branch_event,
)


def verify_gitcode_token(header_value: str, *, secret: str) -> bool:
    if not secret:
        return True
    return hmac.compare_digest(header_value.strip(), secret.strip())


def verify_gitcode_signature(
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


def decode_webhook_payload(body: bytes, *, content_type: str = "") -> dict[str, Any]:
    """Parse GitCode/GitLab webhook body (JSON or form ``payload=``)."""
    if not body or not body.strip():
        raise ValueError("empty webhook body")

    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    text = body.decode("utf-8", errors="replace").strip()

    if ctype == "application/x-www-form-urlencoded" or (
        not ctype and text.startswith("payload=")
    ):
        fields = parse_qs(text, keep_blank_values=True)
        raw = (fields.get("payload") or [""])[0]
        if not raw:
            raise ValueError("empty webhook payload field")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("webhook payload must be a JSON object")
        return parsed

    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("webhook payload must be a JSON object")
    return parsed


def parse_webhook_request(
    body: bytes,
    *,
    delivery_id: str = "",
    token_header: str = "",
    signature_header: str = "",
    secret: str = "",
    content_type: str = "",
) -> Optional[MergeEvent | BranchPushEvent]:
    if secret:
        if token_header and not verify_gitcode_token(token_header, secret=secret):
            raise ValueError("invalid GitCode webhook token")
        if signature_header and not verify_gitcode_signature(
            body,
            signature_header=signature_header,
            secret=secret,
        ):
            raise ValueError("invalid GitCode webhook signature")
        if not token_header and not signature_header:
            raise ValueError("missing GitCode webhook authentication")

    payload = decode_webhook_payload(body, content_type=content_type)
    # Push Hook first: only branch create/delete pass; tip updates return None fast.
    push_event = parse_push_branch_event(payload, delivery_id=delivery_id)
    if push_event is not None:
        return push_event
    kind = str(payload.get("object_kind") or payload.get("event_name") or "").lower()
    if kind == "push":
        return None
    return parse_merge_event(payload, delivery_id=delivery_id)
