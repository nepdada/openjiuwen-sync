"""Format GitHub PR comments for GitCode mirror writeback."""

from __future__ import annotations

import re

META_START = "<!-- bot2-ci-writeback -->"

_HASH_AUTOLINK_RE = re.compile(r"(?<![\w=/&])#(\d+)(?!\d)")
_FENCED_BLOCK_RE = re.compile(r"(```[\s\S]*?```)", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(`[^`\n]+`)")
_MARKDOWN_LINK_RE = re.compile(r"(\[[^\]]*\]\([^)]*\))")


def _escape_hash_segment(segment: str) -> str:
    return _HASH_AUTOLINK_RE.sub(lambda match: f"#\u200b{match.group(1)}", segment)


def _neutralize_outside_protected_regions(segment: str) -> str:
    link_parts: list[str] = []
    for index, piece in enumerate(_MARKDOWN_LINK_RE.split(segment)):
        if index % 2 == 1:
            link_parts.append(piece)
            continue
        inline_parts: list[str] = []
        for inline_piece in _INLINE_CODE_RE.split(piece):
            if inline_piece.startswith("`") and inline_piece.endswith("`"):
                inline_parts.append(inline_piece)
            else:
                inline_parts.append(_escape_hash_segment(inline_piece))
        link_parts.append("".join(inline_parts))
    return "".join(link_parts)


def neutralize_github_hash_autolinks(text: str) -> str:
    if not text:
        return text

    parts: list[str] = []
    for chunk in _FENCED_BLOCK_RE.split(text):
        if chunk.startswith("```") and chunk.endswith("```"):
            parts.append(chunk)
            continue
        parts.append(_neutralize_outside_protected_regions(chunk))
    return "".join(parts)


def format_writeback_comment(
    *,
    head_sha: str,
    body: str,
    stale: bool,
    gitcode_author: str = "",
    gitcode_author_id: str = "",
    gitcode_created_at: str = "",
) -> str:
    lines = [META_START, f"head_sha: `{head_sha}`"]
    author = (gitcode_author or "").strip()
    if author:
        lines.append(f"gitcode_author: `{author}`")
    author_id = (gitcode_author_id or "").strip()
    if author_id:
        lines.append(f"gitcode_user_id: `{author_id}`")
    created_at = (gitcode_created_at or "").strip()
    if created_at:
        lines.append(f"gitcode_created_at: `{created_at}`")
    if stale:
        lines.append(
            "_Stale: GitHub PR head has moved on; "
            "preserving this CI result without changing `ci-running`._"
        )
    lines.append("")
    lines.append(neutralize_github_hash_autolinks(body.strip()))
    return "\n".join(lines)
