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
) -> str:
    lines = [META_START, f"head_sha: `{head_sha}`"]
    if stale:
        lines.append(
            "_Stale: GitHub PR head has moved on; "
            "preserving this CI result without changing `ci-running`._"
        )
    lines.append("")
    lines.append(neutralize_github_hash_autolinks(body.strip()))
    return "\n".join(lines)


def strip_forward_writeback_wrapper(body: str) -> str:
    """Remove Bot2 GitCode→GitHub writeback wrapper from a GitHub comment body."""
    text = (body or "").replace(META_START, "").strip()
    lines = text.splitlines()
    while lines:
        stripped = lines[0].strip()
        if stripped.startswith("head_sha:"):
            lines.pop(0)
            continue
        if stripped.startswith("_Stale:"):
            lines.pop(0)
            continue
        if not stripped:
            lines.pop(0)
            continue
        break
    return "\n".join(lines).strip()
