"""GitCode webhook authentication helpers for Bot4."""

from __future__ import annotations

import hmac


def verify_gitcode_webhook_secret(*, header_token: str, secret: str) -> bool:
    """Verify the GitCode shared webhook token without logging its value."""
    if not secret:
        return True
    return bool(header_token) and hmac.compare_digest(
        header_token.strip(), secret.strip()
    )
