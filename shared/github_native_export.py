"""Markers shared by Bot 0 native export PRs and Bot 1 filtering."""

from __future__ import annotations

import re

NATIVE_EXPORT_PR_MARKER = "<!-- bot0-gitcode-native-export -->"
DEFAULT_NATIVE_EXPORT_BRANCH_PREFIX = "gitcode-mr-"

# Visible attribution on GitHub PRs synced from GitCode (Bot0 / Bot4).
# Mirrors Bot1's "GitHub PR: …" line on the reverse direction.
_GITCODE_SOURCE_LINE_RE = re.compile(
    r"^GitCode PR:\s*#\d+(?:\s*—\s*.+)?\s*$",
    re.MULTILINE,
)


def format_gitcode_pr_source_line(
    *,
    gitcode_mr: int,
    title: str = "",
    web_url: str = "",
) -> str:
    """Return a visible ``GitCode PR: #N — …`` attribution line for GitHub PR bodies."""
    parts: list[str] = [f"#{int(gitcode_mr)}"]
    cleaned_title = (title or "").strip()
    if cleaned_title:
        parts.append(cleaned_title)
    cleaned_url = (web_url or "").strip()
    if cleaned_url:
        parts.append(cleaned_url)
    return "GitCode PR: " + " — ".join(parts)


def strip_gitcode_pr_source_line(body: str | None) -> str:
    """Remove a previously managed GitCode source attribution line from ``body``."""
    text = body or ""
    cleaned = _GITCODE_SOURCE_LINE_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def prepend_gitcode_pr_source_line(
    body: str | None,
    *,
    gitcode_mr: int,
    title: str = "",
    web_url: str = "",
) -> str:
    """Prepend (or replace) the visible GitCode source line on a PR body."""
    source = format_gitcode_pr_source_line(
        gitcode_mr=gitcode_mr,
        title=title,
        web_url=web_url,
    )
    rest = strip_gitcode_pr_source_line(body)
    if rest:
        return f"{source}\n\n{rest}"
    return source
