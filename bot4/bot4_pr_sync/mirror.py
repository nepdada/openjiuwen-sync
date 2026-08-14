"""Reverse GitCode → GitHub mirror lookup for Bot4."""

from __future__ import annotations

from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import ReverseMapResult

__all__ = [
    "ReverseMapResult",
    "is_mapped_gitcode_repo",
    "resolve_gitcode_target",
    "resolve_github_repo",
]


def resolve_gitcode_target(
    mirror_map: MirrorMap, gitcode_owner: str, gitcode_repo: str
) -> MirrorTarget | None:
    return mirror_map.resolve_gitcode_target(gitcode_owner, gitcode_repo)


def resolve_github_repo(mirror_map: MirrorMap, gitcode_repo: str) -> ReverseMapResult:
    return mirror_map.reverse_github_repo(gitcode_repo)


def is_mapped_gitcode_repo(mirror_map: MirrorMap, gitcode_repo: str) -> bool:
    """True when ``gitcode_repo`` (``owner/repo``) is uniquely in ``BOT_MIRROR_MAP``."""
    return resolve_github_repo(mirror_map, gitcode_repo).status == "ok"
