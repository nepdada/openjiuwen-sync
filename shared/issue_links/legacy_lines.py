"""Legacy (pre-fence) Bot1 issue-link line parsing and removal.

These labeled ``Related issue: ...`` lines predate the fenced Related Issues
block. Observations still need to fold them into platform presence so old
PRs/MRs continue to reconcile correctly.
"""

from __future__ import annotations

import re
from typing import Optional

__all__ = [
    "list_legacy_bot1_github_issue_numbers",
    "list_legacy_bot1_gitcode_issue_numbers",
    "remove_legacy_bot1_issue_link_lines",
]


def list_legacy_bot1_github_issue_numbers(body: Optional[str]) -> list[int]:
    """Legacy GitHub-side Bot1 issue numbers from labeled closing lines."""
    if not body:
        return []
    found: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(
        r"(?im)^Related issue:\s*Fixes\s+#(\d+)\s*$",
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    return found


def list_legacy_bot1_gitcode_issue_numbers(
    body: Optional[str],
    *,
    owner: str,
    repo: str,
) -> list[int]:
    """Legacy GitCode-side Bot1 issue numbers from ``Related issue:`` labeled lines only."""
    if not body:
        return []
    found: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(
        r"(?im)^Related issue:\s*Fixes\s+#(\d+)\s*$",
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    for match in re.finditer(
        rf"(?im)^Related issue:\s*\[#(\d+)\]\(https://gitcode\.com/{re.escape(owner)}/{re.escape(repo)}/issues/\1\)\s*$",
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    return found


def remove_legacy_bot1_issue_link_lines(
    body: str,
    *,
    gitcode_owner: str = "",
    gitcode_repo: str = "",
) -> str:
    """Remove legacy Bot1 labeled issue-link lines; preserve author bare ``Fixes #N``."""
    text = body or ""
    if not text:
        return text

    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        drop = False
        if re.fullmatch(r"(?i)Related issue:\s*Fixes\s+#\d+", stripped):
            drop = True
        elif gitcode_owner and gitcode_repo:
            labeled = re.fullmatch(
                rf"(?i)Related issue:\s*\[#(\d+)\]\(https://gitcode\.com/{re.escape(gitcode_owner)}/{re.escape(gitcode_repo)}/issues/\1\)",
                stripped,
            )
            drop = bool(labeled)
        elif re.fullmatch(
            r"(?i)Related issue:\s*\[#\d+\]\(https://gitcode\.com/[^/\s]+/[^/\s]+/issues/\d+\)",
            stripped,
        ):
            drop = True
        if not drop:
            kept.append(line)

    return "".join(kept)
