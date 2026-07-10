"""Format Bot0 background comment sync bodies."""

from __future__ import annotations

import re

from shared.gitcode_comments.format import neutralize_github_hash_autolinks

DEFAULT_COMMENT_SYNC_MARKER = "<!-- bot0-gitcode-comment-sync -->"

_GITCODE_COMMENT_ID_RE = re.compile(
    r"gitcode_comment_id:\s*`?([0-9]+)`?",
    re.IGNORECASE,
)


def format_sync_comment(
    *,
    marker: str,
    gitcode_comment_id: str,
    body: str,
    gitcode_author: str = "",
    gitcode_created_at: str = "",
) -> str:
    lines = [
        marker,
        f"gitcode_comment_id: `{gitcode_comment_id}`",
    ]
    author = (gitcode_author or "").strip()
    if author:
        lines.append(f"gitcode_author: `{author}`")
    created_at = (gitcode_created_at or "").strip()
    if created_at:
        lines.append(f"gitcode_created_at: `{created_at}`")
    lines.append("")
    lines.append(neutralize_github_hash_autolinks((body or "").strip()))
    return "\n".join(lines)


def extract_gitcode_comment_id(body: str) -> str:
    match = _GITCODE_COMMENT_ID_RE.search(body or "")
    return match.group(1) if match else ""


def extract_synced_ids_from_github_comments(
    comments: list[dict[str, object]],
    *,
    marker: str,
) -> dict[str, str]:
    """Map GitCode comment id -> GitHub issue comment id from existing bodies."""
    synced: dict[str, str] = {}
    for item in comments:
        body = str(item.get("body") or "")
        if marker not in body:
            continue
        gitcode_id = extract_gitcode_comment_id(body)
        github_id = item.get("id")
        if gitcode_id and github_id is not None:
            synced[gitcode_id] = str(github_id)
    return synced
