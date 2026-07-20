"""Reverse GitCode → GitHub mirror lookup for Bot3."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from shared.config.mirror_map import MirrorMap, MirrorTarget


@dataclass(frozen=True)
class ReverseMapResult:
    status: Literal["ok", "unmapped", "ambiguous"]
    github_repo: str = ""
    candidates: tuple[str, ...] = ()


def resolve_gitcode_repo(
    mirror_map: MirrorMap, github_repo: str
) -> MirrorTarget | None:
    """Resolve a GitHub repository to its configured GitCode mirror."""
    return mirror_map.resolve(github_repo)


def _parse_gitcode_repo(gitcode_repo: str) -> tuple[str, str] | None:
    cleaned = (gitcode_repo or "").strip().strip("/")
    if "/" not in cleaned:
        return None
    owner, repo = cleaned.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        return None
    return owner, repo


def _target_matches(target: MirrorTarget, gitcode_owner: str, gitcode_repo: str) -> bool:
    return (
        target.gitcode_owner.lower() == gitcode_owner.lower()
        and target.gitcode_repo.lower() == gitcode_repo.lower()
    )


def resolve_github_repo(mirror_map: MirrorMap, gitcode_repo: str) -> ReverseMapResult:
    parsed = _parse_gitcode_repo(gitcode_repo)
    if parsed is None:
        return ReverseMapResult(status="unmapped")

    owner, repo = parsed
    matches = [
        github_key
        for github_key, target in mirror_map.entries.items()
        if _target_matches(target, owner, repo)
    ]

    if mirror_map.default is not None and _target_matches(mirror_map.default, owner, repo):
        if not matches:
            return ReverseMapResult(status="unmapped")

    if len(matches) == 1:
        return ReverseMapResult(status="ok", github_repo=matches[0])
    if len(matches) > 1:
        return ReverseMapResult(status="ambiguous", candidates=tuple(sorted(matches)))
    return ReverseMapResult(status="unmapped")
