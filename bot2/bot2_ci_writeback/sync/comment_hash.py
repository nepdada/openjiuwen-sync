"""Content hashing for comment edit echo suppression."""

from __future__ import annotations

import hashlib


def hash_comment_body(body: str) -> str:
    """Stable hash of outbound comment body (trimmed). Prefix ``v1:`` for future bumps."""
    normalized = (body or "").strip().encode("utf-8")
    digest = hashlib.sha256(normalized).hexdigest()
    return f"v1:{digest}"
