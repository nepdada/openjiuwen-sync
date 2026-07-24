"""Parse GitHub PR references embedded in GitCode PR bodies (Bot 1 / Bot 4)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from shared.bot4_pr_sync import parse_bot4_meta

META_START = "<!-- bot1-mirror-meta -->"
META_END = "<!-- /bot1-mirror-meta -->"

_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)
_LOOSE_FIELD_RE = re.compile(r"^([a-z_]+):\s*(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class GitHubMirrorRef:
    github_pr: int
    github_repo: str
    # Bot4 sync PRs carry the fork head branch (e.g. sync/pr-70) for post-merge cleanup.
    github_branch: str = ""
    # True when resolved from bot4-pr-sync-meta (not Bot1 mirror meta).
    is_bot4: bool = False


def _fields_from_block(block: str) -> dict[str, str]:
    return {match.group(1): match.group(2).strip() for match in _FIELD_RE.finditer(block)}


def _build_ref(fields: dict[str, str], *, is_bot4: bool = False) -> Optional[GitHubMirrorRef]:
    if "github_pr" not in fields:
        return None
    try:
        github_pr = int(fields["github_pr"])
    except ValueError:
        return None
    github_repo = fields.get("github_repo") or fields.get("base_repo")
    if not github_repo:
        return None
    return GitHubMirrorRef(
        github_pr=github_pr,
        github_repo=github_repo,
        github_branch=str(fields.get("github_branch") or "").strip(),
        is_bot4=is_bot4,
    )


def parse_github_mirror_ref(body: Optional[str]) -> Optional[GitHubMirrorRef]:
    """Return GitHub PR reference when Bot 1 or Bot 4 metadata is present.

    Bot 1 ``bot1-mirror-meta`` is tried first; then Bot 4 ``bot4-pr-sync-meta``.
    Native export fallback in the handler runs only when neither is present.
    """
    if not body:
        return None

    if META_START in body:
        start = body.index(META_START) + len(META_START)
        end = body.index(META_END, start) if META_END in body[start:] else len(body)
        ref = _build_ref(_fields_from_block(body[start:end]))
        if ref is not None:
            return ref

    bot4 = parse_bot4_meta(body)
    if bot4 is not None:
        return GitHubMirrorRef(
            github_pr=bot4.github_pr,
            github_repo=bot4.github_repo,
            github_branch=str(bot4.github_branch or "").strip(),
            is_bot4=True,
        )

    ref = _build_ref(_fields_from_block(body))
    if ref is not None:
        return ref

    loose: dict[str, str] = {}
    for match in _LOOSE_FIELD_RE.finditer(body):
        key = match.group(1)
        if key in {"github_pr", "github_repo", "base_repo", "github_branch"}:
            loose[key] = match.group(2).strip()
    return _build_ref(loose)
