"""Format Bot0 background comment sync bodies."""

from __future__ import annotations

import re

from shared.gitcode_comments.format import neutralize_github_hash_autolinks

DEFAULT_COMMENT_SYNC_MARKER = "<!-- bot0-gitcode-comment-sync -->"

_LEGACY_GITCODE_COMMENT_ID_RE = re.compile(
    r"gitcode_comment_id:\s*`?(\S+?)`?",
    re.IGNORECASE,
)
_EMBEDDED_COMMENT_ID_RE = re.compile(
    r"<!--\s*[^\n]*?\bid:\s*(\S+)\s*-->",
    re.IGNORECASE,
)


def _sync_marker_with_id(marker: str, gitcode_comment_id: str) -> str:
    text = (marker or "").strip()
    comment_id = (gitcode_comment_id or "").strip()
    if text.startswith("<!--") and text.endswith("-->"):
        inner = text[4:-3].strip()
        return f"<!-- {inner} id:{comment_id} -->"
    return f"{text} id:{comment_id}"


def _marker_present(body: str, marker: str) -> bool:
    stem = (marker or "").strip()
    if stem.startswith("<!--") and stem.endswith("-->"):
        stem = stem[4:-3].strip()
    return stem in (body or "")


def format_sync_comment(
    *,
    marker: str,
    gitcode_comment_id: str,
    body: str,
) -> str:
    lines = [
        _sync_marker_with_id(marker, gitcode_comment_id),
        "",
        neutralize_github_hash_autolinks((body or "").strip()),
    ]
    return "\n".join(lines)


def extract_gitcode_comment_id(body: str) -> str:
    embedded = _EMBEDDED_COMMENT_ID_RE.search(body or "")
    if embedded:
        return embedded.group(1)
    legacy = _LEGACY_GITCODE_COMMENT_ID_RE.search(body or "")
    return legacy.group(1) if legacy else ""


def extract_synced_ids_from_github_comments(
    comments: list[dict[str, object]],
    *,
    marker: str,
) -> dict[str, str]:
    """Map GitCode comment id -> GitHub issue comment id from existing bodies."""
    synced: dict[str, str] = {}
    for item in comments:
        body = str(item.get("body") or "")
        if not _marker_present(body, marker):
            continue
        gitcode_id = extract_gitcode_comment_id(body)
        github_id = item.get("id")
        if gitcode_id and github_id is not None:
            synced[gitcode_id] = str(github_id)
    return synced
