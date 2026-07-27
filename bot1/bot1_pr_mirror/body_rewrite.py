"""Rewrite GitHub PR body links for GitCode mirror descriptions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from bot1_pr_mirror.bot3_registry import lookup_gitcode_issue_by_github
from bot1_pr_mirror.bot4_registry import lookup_gitcode_pr_by_github
from bot1_pr_mirror.state.base import StateStore
from shared.bot4_pr_sync import strip_bot4_meta
from shared.cross_platform_links import (
    MappedGitcodeIssue,
    MappedGitcodePr,
    compose_github_pr_lookups,
    prepare_github_to_gitcode_body,
)
from shared.issue_links import strip_related_issues_block


def rewrite_github_pr_body_for_gitcode(
    body: str,
    *,
    github_repo: str,
    bot3_state_file: Optional[Path] = None,
    store: Optional[StateStore] = None,
    bot4_state_file: Optional[Path] = None,
) -> str:
    """Map GitHub issue/PR refs to GitCode links; leave unmapped refs unchanged.

    PR lookup order: Bot1 active syncs, then Bot4 ``bot4-pr-state.json`` (RO).
    Related-issues fences and Bot4 meta are stripped so body sync does not
    carry managed blocks into ``bot1-source-body`` (issue-link poller owns them).
    """
    text = strip_related_issues_block(strip_bot4_meta(body))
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

    def bot1_pr_lookup(repo: str, number: int) -> Optional[MappedGitcodePr]:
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

    def bot4_pr_lookup(repo: str, number: int) -> Optional[MappedGitcodePr]:
        if bot4_state_file is None:
            return None
        mapped = lookup_gitcode_pr_by_github(
            bot4_state_file,
            github_repo=repo,
            github_pr=number,
        )
        if mapped is None:
            return None
        return MappedGitcodePr(
            gitcode_owner=mapped.gitcode_owner,
            gitcode_repo=mapped.gitcode_repo_name,
            gitcode_pr_number=mapped.gitcode_mr,
        )

    return prepare_github_to_gitcode_body(
        text,
        github_repo=github_repo,
        lookup=issue_lookup,
        pr_lookup=compose_github_pr_lookups(bot1_pr_lookup, bot4_pr_lookup),
    )
