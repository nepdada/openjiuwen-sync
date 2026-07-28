"""Visible cross-platform PR pairing line for Bot1 / Bot4 bodies.

Format (human-visible, outside hidden meta)::

    Paired: GitHub #42 ↔ GitCode !18
"""

from __future__ import annotations

import re

_PAIR_LINE_RE = re.compile(
    r"^Paired:\s*GitHub\s*#(\d+)\s*↔\s*GitCode\s*!(\d+)\s*$",
    re.MULTILINE,
)
_BOT1_META_END = "<!-- /bot1-mirror-meta -->"


def format_pr_pair_line(*, github_pr: int, gitcode_mr: int) -> str:
    """Return the visible pairing line for a GitHub PR ↔ GitCode MR pair."""
    return f"Paired: GitHub #{int(github_pr)} ↔ GitCode !{int(gitcode_mr)}"


def strip_pr_pair_line(body: str | None) -> str:
    """Remove a previously managed pairing line from ``body``."""
    cleaned = _PAIR_LINE_RE.sub("", body or "")
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def upsert_pr_pair_line(
    body: str | None,
    *,
    github_pr: int,
    gitcode_mr: int,
) -> str:
    """Insert or replace the pairing line in a PR/MR body.

    When a Bot1 mirror-meta fence is present, the line is placed immediately
    after that fence so it stays visible above free-form description text.
    Otherwise the line is prepended.
    """
    gh = int(github_pr)
    gc = int(gitcode_mr)
    if gh <= 0 or gc <= 0:
        return body or ""

    line = format_pr_pair_line(github_pr=gh, gitcode_mr=gc)
    text = strip_pr_pair_line(body)

    idx = text.find(_BOT1_META_END)
    if idx >= 0:
        insert_at = idx + len(_BOT1_META_END)
        before = text[:insert_at].rstrip()
        after = text[insert_at:].lstrip("\n")
        if after:
            return f"{before}\n\n{line}\n\n{after}"
        return f"{before}\n\n{line}"

    if text:
        return f"{line}\n\n{text}"
    return line
