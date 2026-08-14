"""Rewrite GitHub PR body links for GitCode mirror descriptions."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

from bot1_pr_mirror.bot3_registry import lookup_gitcode_issue_by_github
from bot1_pr_mirror.bot4_registry import lookup_gitcode_pr_by_github
from bot1_pr_mirror.state.base import StateStore
from shared.bot0_native_export_registry import (
    lookup_gitcode_pr_by_github as lookup_bot0_pr,
)
from shared.bot4_pr_sync import strip_bot4_meta
from shared.config.mirror_map import MirrorMap
from shared.cross_platform_links import (
    MappedGitcodeIssue,
    MappedGitcodePr,
    compose_github_pr_lookups,
    prepare_github_to_gitcode_body,
)
from shared.issue_links import strip_related_issues_block
from shared.pr_pair_line import strip_pr_pair_line


def rewrite_github_pr_body_for_gitcode(
    body: str,
    *,
    github_repo: str,
    bot3_state_file: Optional[Path] = None,
    store: Optional[StateStore] = None,
    bot4_state_file: Optional[Path] = None,
    bot0_state_files: Optional[Sequence[Path]] = None,
    bot0_state_file: Optional[Path] = None,
    mirror_map: Optional[MirrorMap] = None,
) -> str:
    """Map GitHub issue/PR refs to GitCode links; leave unmapped refs unchanged.

    PR lookup order: Bot1 active syncs, Bot4 mappings, then Bot0 native exports
    (production and/or studio state files, first match wins).
    Related-issues fences, Bot4 meta, and the Paired line are stripped so body
    sync does not carry managed blocks into ``bot1-source-body``.
    """
    text = strip_pr_pair_line(strip_related_issues_block(strip_bot4_meta(body)))
    if not text:
        return ""

    bot0_paths: list[Path] = []
    for path in bot0_state_files or ():
        if path is not None:
            bot0_paths.append(Path(path))
    if bot0_state_file is not None:
        bot0_paths.append(Path(bot0_state_file))
    # Preserve order, drop duplicates.
    seen: set[str] = set()
    deduped_bot0: list[Path] = []
    for path in bot0_paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        deduped_bot0.append(path)

    def issue_lookup(repo: str, number: int) -> Optional[MappedGitcodeIssue]:
        if bot3_state_file is None:
            return None
        mapped = lookup_gitcode_issue_by_github(
            bot3_state_file,
            github_repo=repo,
            github_issue_number=number,
            mirror_map=mirror_map,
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
            mirror_map=mirror_map,
        )
        if mapped is None:
            return None
        return MappedGitcodePr(
            gitcode_owner=mapped.gitcode_owner,
            gitcode_repo=mapped.gitcode_repo_name,
            gitcode_pr_number=mapped.gitcode_mr,
        )

    def _bot0_lookup_one(path: Path, repo: str, number: int) -> Optional[MappedGitcodePr]:
        mapped = lookup_bot0_pr(
            path,
            github_repo=repo,
            github_pr=number,
            log_tag="bot1",
            mirror_map=mirror_map,
        )
        if mapped is None:
            return None
        owner, _, name = mapped.gitcode_repo.partition("/")
        if not owner or not name:
            return None
        return MappedGitcodePr(
            gitcode_owner=owner,
            gitcode_repo=name,
            gitcode_pr_number=mapped.gitcode_mr,
        )

    bot0_lookups = [
        (lambda repo, number, p=path: _bot0_lookup_one(p, repo, number))
        for path in deduped_bot0
    ]

    return prepare_github_to_gitcode_body(
        text,
        github_repo=github_repo,
        lookup=issue_lookup,
        pr_lookup=compose_github_pr_lookups(
            bot1_pr_lookup, bot4_pr_lookup, *bot0_lookups
        ),
    )
