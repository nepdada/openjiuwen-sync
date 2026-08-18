"""Rewrite GitCode MR body links for GitHub Bot4 sync PRs."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from bot4_pr_sync.bot1_registry import lookup_github_pr_by_gitcode as lookup_bot1_pr
from bot4_pr_sync.bot3_registry import lookup_github_issue_by_gitcode
from bot4_pr_sync.mirror import is_mapped_gitcode_repo
from bot4_pr_sync.state import StateStore
from shared.bot0_native_export_registry import (
    lookup_github_pr_by_gitcode as lookup_bot0_pr,
)
from shared.config.mirror_map import MirrorMap
from shared.cross_platform_links import (
    MappedGithubIssue,
    MappedGithubPr,
    compose_gitcode_pr_lookups,
    prepare_gitcode_to_github_body,
)


def rewrite_gitcode_mr_body_for_github(
    body: str,
    *,
    github_repo: str,
    bot3_state_file: Optional[Path] = None,
    bot1_state_file: Optional[Path] = None,
    bot0_state_file: Optional[Path] = None,
    store: Optional[StateStore] = None,
    mirror_map: Optional[MirrorMap] = None,
) -> str:
    """Neutralize bare ``#N``, then map GitCode issue/PR links to GitHub refs.

    PR lookup order: Bot4 own mappings, Bot1 mirrors, then Bot0 native exports.
    When ``mirror_map`` is set, Bot4 store lookups only use repos in that map.
    """
    text = (body or "").strip()
    if not text:
        return ""

    def issue_lookup(repo: str, number: int) -> Optional[MappedGithubIssue]:
        if bot3_state_file is None:
            return None
        mapped = lookup_github_issue_by_gitcode(
            bot3_state_file,
            gitcode_repo=repo,
            gitcode_issue_number=number,
            mirror_map=mirror_map,
        )
        if mapped is None:
            return None
        return MappedGithubIssue(
            github_repo=mapped.github_repo,
            github_issue_number=mapped.github_issue_number,
        )

    def bot4_pr_lookup(repo: str, number: int) -> Optional[MappedGithubPr]:
        if store is None:
            return None
        cleaned = (repo or "").strip()
        if mirror_map is not None and not is_mapped_gitcode_repo(mirror_map, cleaned):
            return None
        mapping = store.get_mapping(cleaned, int(number))
        if (
            mapping is None
            or not mapping.github_repo
            or int(mapping.github_pr) <= 0
        ):
            return None
        return MappedGithubPr(
            github_repo=mapping.github_repo,
            github_pr=int(mapping.github_pr),
        )

    def bot1_pr_lookup(repo: str, number: int) -> Optional[MappedGithubPr]:
        if bot1_state_file is None:
            return None
        mapped = lookup_bot1_pr(
            bot1_state_file,
            gitcode_repo=repo,
            gitcode_mr=number,
            mirror_map=mirror_map,
        )
        if mapped is None:
            return None
        return MappedGithubPr(
            github_repo=mapped.github_repo,
            github_pr=mapped.github_pr,
        )

    def bot0_pr_lookup(repo: str, number: int) -> Optional[MappedGithubPr]:
        if bot0_state_file is None:
            return None
        mapped = lookup_bot0_pr(
            bot0_state_file,
            gitcode_repo=repo,
            gitcode_mr=number,
            log_tag="bot4",
            mirror_map=mirror_map,
        )
        if mapped is None:
            return None
        return MappedGithubPr(
            github_repo=mapped.github_repo,
            github_pr=mapped.github_pr,
        )

    return prepare_gitcode_to_github_body(
        text,
        github_repo=github_repo,
        lookup=issue_lookup,
        pr_lookup=compose_gitcode_pr_lookups(
            bot4_pr_lookup, bot1_pr_lookup, bot0_pr_lookup
        ),
    )
