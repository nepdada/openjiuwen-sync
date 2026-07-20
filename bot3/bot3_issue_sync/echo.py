"""Echo detection helpers for bidirectional issue sync."""

from __future__ import annotations

import hashlib
import re

from bot3_issue_sync.metadata import (
    COMMENT_META_START,
    ISSUE_META_START,
    META_END,
)

_SOURCE_NOTE_RE = re.compile(
    r"^Mirrored from (?:GitCode|GitHub) issue:.*$",
    re.MULTILINE | re.IGNORECASE,
)


def _strip_meta_block(body: str, start: str) -> str:
    while start in body:
        block_start = body.index(start)
        end = body.index(META_END, block_start) + len(META_END)
        body = body[:block_start] + body[end:]
    return body


def strip_bot_metadata(body: str) -> str:
    """Remove bot3 issue/comment metadata HTML comment blocks."""
    text = body or ""
    text = _strip_meta_block(text, ISSUE_META_START)
    text = _strip_meta_block(text, COMMENT_META_START)
    return text


def strip_source_note(body: str) -> str:
    """Remove visible mirrored-from banners (defensive)."""
    return _SOURCE_NOTE_RE.sub("", body or "")


def normalize_user_body(body: str) -> str:
    """Strip bot metadata and source notes, then trim."""
    return strip_source_note(strip_bot_metadata(body)).strip()


def hash_user_body(body: str) -> str:
    """Stable hash of normalized user body. Prefix ``v1:`` for future bumps."""
    normalized = normalize_user_body(body).encode("utf-8")
    digest = hashlib.sha256(normalized).hexdigest()
    return f"v1:{digest}"


def is_create_echo(*, meta_source: str | None, inbound_side: str) -> bool:
    """True when inbound create carries metadata from the other side."""
    expected_source = {"github": "gitcode", "gitcode": "github"}.get(inbound_side)
    return meta_source == expected_source


def is_edit_echo(
    *,
    inbound_hash: str,
    stored_hash: str | None,
    last_write_source: str | None,
    inbound_side: str,
) -> bool:
    """True when inbound edit is the bounce of our own write on this side."""
    if stored_hash is None or last_write_source is None:
        return False
    return stored_hash == inbound_hash and last_write_source == inbound_side
