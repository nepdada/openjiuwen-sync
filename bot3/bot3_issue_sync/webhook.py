"""GitCode webhook authentication helpers for Bot3."""

from __future__ import annotations

import hashlib
import hmac


def verify_github_signature(body: bytes, *, signature_header: str, secret: str) -> bool:
    """Verify GitHub's sha256 webhook signature without logging secrets."""
    if not secret:
        return True
    if not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, provided)


def verify_gitcode_webhook_secret(*, header_token: str, secret: str) -> bool:
    """Verify the GitCode shared webhook token without logging its value."""
    if not secret:
        return True
    return bool(header_token) and hmac.compare_digest(
        header_token.strip(), secret.strip()
    )
