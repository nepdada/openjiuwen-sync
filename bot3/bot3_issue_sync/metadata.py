"""Hidden metadata for Bot3 GitHub issue/comment bodies."""

from __future__ import annotations

import re

ISSUE_META_START = "<!-- bot3-issue-sync-meta"
COMMENT_META_START = "<!-- bot3-comment-sync-meta"
META_END = "-->"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)


def _format_meta_block(*, start: str, fields: dict[str, str]) -> str:
    lines = [start]
    for key, value in fields.items():
        if value:
            lines.append(f"{key}: {value}")
    lines.append(META_END)
    return "\n".join(lines)


def _parse_meta_block(body: str, start: str) -> dict[str, str] | None:
    if not body or start not in body:
        return None
    block_start = body.index(start) + len(start)
    end = body.index(META_END, block_start)
    block = body[block_start:end]
    fields: dict[str, str] = {}
    for match in _FIELD_RE.finditer(block):
        fields[match.group(1)] = match.group(2).strip()
    return fields or None


def _author_field(gitcode_author: str | None) -> dict[str, str]:
    if not gitcode_author:
        return {}
    text = gitcode_author.strip()
    if not text:
        return {}
    if not text.startswith("@"):
        text = f"@{text}"
    return {"gitcode_author": text}


def format_github_issue_body(
    *,
    body: str,
    gitcode_repo: str,
    gitcode_issue_id: str,
    gitcode_issue_number: int,
    gitcode_issue_url: str,
    github_repo: str,
    github_issue_number: int,
    gitcode_author: str | None = None,
) -> str:
    """Regenerate GitHub issue body from GitCode content + hidden metadata."""
    meta = _format_meta_block(
        start=ISSUE_META_START,
        fields={
            "schema_version": "1",
            "source": "gitcode",
            "gitcode_repo": gitcode_repo,
            "gitcode_issue_id": gitcode_issue_id,
            "gitcode_issue_number": str(gitcode_issue_number),
            "gitcode_issue_url": gitcode_issue_url,
            "github_repo": github_repo,
            "github_issue_number": str(github_issue_number),
            **_author_field(gitcode_author),
        },
    )
    parts = [body.strip(), meta]
    return "\n\n".join(part for part in parts if part)


def format_github_comment_body(
    *,
    body: str,
    gitcode_repo: str,
    gitcode_issue_number: int,
    gitcode_comment_id: str,
    gitcode_comment_url: str,
    gitcode_author: str | None = None,
) -> str:
    """Regenerate GitHub comment body from GitCode content + hidden metadata."""
    meta = _format_meta_block(
        start=COMMENT_META_START,
        fields={
            "schema_version": "1",
            "source": "gitcode",
            "gitcode_repo": gitcode_repo,
            "gitcode_issue_number": str(gitcode_issue_number),
            "gitcode_comment_id": gitcode_comment_id,
            "gitcode_comment_url": gitcode_comment_url,
            **_author_field(gitcode_author),
        },
    )
    parts = [body.strip(), meta]
    return "\n\n".join(part for part in parts if part)


def parse_issue_meta(body: str) -> dict[str, str] | None:
    return _parse_meta_block(body, ISSUE_META_START)


def parse_comment_meta(body: str) -> dict[str, str] | None:
    return _parse_meta_block(body, COMMENT_META_START)


def has_bot3_gitcode_source(body: str) -> bool:
    return "source: gitcode" in body
