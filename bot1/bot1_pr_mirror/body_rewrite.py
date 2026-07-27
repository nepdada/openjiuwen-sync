"""Rewrite GitHub PR body links for GitCode mirror descriptions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from bot1_pr_mirror.bot3_registry import lookup_gitcode_issue_by_github
from bot1_pr_mirror.state.base import StateStore
from shared.cross_platform_links import (
    MappedGitcodeIssue,
    MappedGitcodePr,
    prepare_github_to_gitcode_body,
)


def rewrite_github_pr_body_for_gitcode(
    body: str,
    *,
    github_repo: str,
    bot3_state_file: Optional[Path] = None,
    store: Optional[StateStore] = None,
) -> str:
    """Map GitHub issue/PR refs to GitCode links; leave unmapped refs unchanged."""
    text = (body or "").strip()
    if not text:
        return ""

    def issue_lookup(repo: str, number: int) -> Optional[MappedGitcodeIssue]:
        if bot3_state_file is None:
            return None
        mapped = lookup_gitcode_issue_by_github(
            bot3_state_file,
            github_repo=repo,
            github_issue_number=number,
        )
        if mapped is None:
            return None
        return MappedGitcodeIssue(
            gitcode_repo=mapped.gitcode_repo,
            gitcode_issue_number=mapped.gitcode_issue_number,
        )

    def pr_lookup(repo: str, number: int) -> Optional[MappedGitcodePr]:
        if store is None:
            return None
        record = store.get_sync(f"{(repo or '').strip()}#{int(number)}")
        if (
            record is None
            or record.status != "active"
            or not record.gitcode_owner
            or not record.gitcode_repo
            or not record.gitcode_pr_number
            or int(record.gitcode_pr_number) <= 0
        ):
            return None
        return MappedGitcodePr(
            gitcode_owner=record.gitcode_owner,
            gitcode_repo=record.gitcode_repo,
            gitcode_pr_number=int(record.gitcode_pr_number),
        )

    return prepare_github_to_gitcode_body(
        text,
        github_repo=github_repo,
        lookup=issue_lookup,
        pr_lookup=pr_lookup,
    )
