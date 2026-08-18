"""Reverse GitCode → GitHub mirror lookup for Bot3."""

from __future__ import annotations

from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import ReverseMapResult

__all__ = ["ReverseMapResult", "resolve_gitcode_repo", "resolve_github_repo"]


def resolve_gitcode_repo(
    mirror_map: MirrorMap, github_repo: str
) -> MirrorTarget | None:
    """Resolve a GitHub repository to its configured GitCode mirror."""
    return mirror_map.resolve(github_repo)


def resolve_github_repo(mirror_map: MirrorMap, gitcode_repo: str) -> ReverseMapResult:
    return mirror_map.reverse_github_repo(gitcode_repo)
