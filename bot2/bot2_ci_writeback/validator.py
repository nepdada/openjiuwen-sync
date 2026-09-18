"""Validate mirror head_sha against live GitHub PR."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from shared.logging.console import log
from shared.utils.sha import normalize_sha


@dataclass(frozen=True)
class ValidationResult:
    github_repo: str
    github_pr: int
    mirror_head_sha: str
    github_head_sha: Optional[str]
    stale: bool
    reason: str = ""


class HeadShaValidator:
    def __init__(self, github: GitHubWritebackClient) -> None:
        self._github = github

    def validate(
        self,
        *,
        github_repo: str,
        github_pr: int,
        mirror_head_sha: str,
    ) -> ValidationResult:
        mirror_sha = normalize_sha(mirror_head_sha)
        try:
            current = self._github.current_head_sha(github_repo, github_pr)
        except Exception as exc:
            log(
                "bot2",
                f"head_sha lookup failed {github_repo}#{github_pr}: {exc}",
            )
            return ValidationResult(
                github_repo=github_repo,
                github_pr=github_pr,
                mirror_head_sha=mirror_sha,
                github_head_sha=None,
                stale=True,
                reason=f"github_lookup_failed: {exc}",
            )

        if current is None:
            return ValidationResult(
                github_repo=github_repo,
                github_pr=github_pr,
                mirror_head_sha=mirror_sha,
                github_head_sha=None,
                stale=True,
                reason="github_head_sha_missing",
            )

        stale = current != mirror_sha
        if stale:
            log(
                "bot2",
                f"stale result {github_repo}#{github_pr} "
                f"mirror={mirror_sha[:7]} github={current[:7]} — "
                f"will write back without changing ci-pipeline-running",
            )
        return ValidationResult(
            github_repo=github_repo,
            github_pr=github_pr,
            mirror_head_sha=mirror_sha,
            github_head_sha=current,
            stale=stale,
            reason="head_sha_mismatch" if stale else "ok",
        )
