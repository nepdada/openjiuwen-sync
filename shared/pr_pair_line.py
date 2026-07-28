"""Visible cross-platform PR pairing line for Bot0 / Bot1 / Bot4 bodies.

Format (human-visible, outside hidden meta)::

    Paired: [GitHub #42](https://github.com/org/repo/pull/42) ↔ [GitCode !18](https://gitcode.com/org/repo/pull/18)
"""

from __future__ import annotations

import re

# Plain (legacy) and markdown-linked Paired lines.
_PAIR_LINE_RE = re.compile(
    r"^Paired:\s*(?:\[GitHub\s*#\d+\]\([^)]+\)|GitHub\s*#\d+)\s*↔\s*"
    r"(?:\[GitCode\s*!\d+\]\([^)]+\)|GitCode\s*!\d+)\s*$",
    re.MULTILINE,
)
# Legacy Bot4 / Bot0 directional attribution on GitHub bodies.
_GITCODE_SOURCE_LINE_RE = re.compile(
    r"^GitCode PR:\s*#\d+(?:\s*—\s*.+)?\s*$",
    re.MULTILINE,
)
# Legacy Bot1 directional attribution on GitCode bodies.
_GITHUB_SOURCE_LINE_RE = re.compile(
    r"^GitHub PR:\s*.+$",
    re.MULTILINE,
)
_BOT1_META_END = "<!-- /bot1-mirror-meta -->"


def github_pull_url(github_repo: str, number: int) -> str:
    """Synthesize a GitHub PR URL from ``owner/repo`` + number."""
    repo = (github_repo or "").strip().strip("/")
    return f"https://github.com/{repo}/pull/{int(number)}"


def gitcode_pull_url(owner: str, repo: str, number: int) -> str:
    """Synthesize a GitCode PR URL (``/pull/N`` form)."""
    return (
        f"https://gitcode.com/{(owner or '').strip()}/{(repo or '').strip()}"
        f"/pull/{int(number)}"
    )


def format_pr_pair_line(
    *,
    github_pr: int,
    gitcode_mr: int,
    github_repo: str = "",
    gitcode_owner: str = "",
    gitcode_repo: str = "",
    github_url: str = "",
    gitcode_url: str = "",
) -> str:
    """Return the visible pairing line for a GitHub PR ↔ GitCode MR pair."""
    gh_n = int(github_pr)
    gc_n = int(gitcode_mr)
    gh_url = (github_url or "").strip()
    if not gh_url and (github_repo or "").strip():
        gh_url = github_pull_url(github_repo, gh_n)
    gc_url = (gitcode_url or "").strip()
    if not gc_url and (gitcode_owner or "").strip() and (gitcode_repo or "").strip():
        gc_url = gitcode_pull_url(gitcode_owner, gitcode_repo, gc_n)

    gh = f"[GitHub #{gh_n}]({gh_url})" if gh_url else f"GitHub #{gh_n}"
    gc = f"[GitCode !{gc_n}]({gc_url})" if gc_url else f"GitCode !{gc_n}"
    return f"Paired: {gh} ↔ {gc}"


def strip_pr_pair_line(body: str | None) -> str:
    """Remove managed pairing / legacy source attribution lines from ``body``."""
    cleaned = body or ""
    cleaned = _PAIR_LINE_RE.sub("", cleaned)
    cleaned = _GITCODE_SOURCE_LINE_RE.sub("", cleaned)
    cleaned = _GITHUB_SOURCE_LINE_RE.sub("", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def upsert_pr_pair_line(
    body: str | None,
    *,
    github_pr: int,
    gitcode_mr: int,
    github_repo: str = "",
    gitcode_owner: str = "",
    gitcode_repo: str = "",
    github_url: str = "",
    gitcode_url: str = "",
) -> str:
    """Insert or replace the pairing line in a PR/MR body.

    When a Bot1 mirror-meta fence is present, the line is placed immediately
    after that fence so it stays visible above free-form description text.
    Otherwise the line is prepended.

    Also strips legacy ``GitCode PR:`` / ``GitHub PR:`` attribution lines.
    """
    gh = int(github_pr)
    gc = int(gitcode_mr)
    if gh <= 0 or gc <= 0:
        return body or ""

    line = format_pr_pair_line(
        github_pr=gh,
        gitcode_mr=gc,
        github_repo=github_repo,
        gitcode_owner=gitcode_owner,
        gitcode_repo=gitcode_repo,
        github_url=github_url,
        gitcode_url=gitcode_url,
    )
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
