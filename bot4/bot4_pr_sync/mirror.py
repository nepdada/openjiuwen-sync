"""Reverse GitCode → GitHub mirror lookup for Bot4."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from shared.config.mirror_map import MirrorMap, MirrorTarget


@dataclass(frozen=True)
class ReverseMapResult:
    status: Literal["ok", "unmapped", "ambiguous"]
    github_repo: str = ""
    candidates: tuple[str, ...] = ()


def resolve_gitcode_target(
    mirror_map: MirrorMap, gitcode_owner: str, gitcode_repo: str
) -> MirrorTarget | None:
    return mirror_map.resolve_gitcode_target(gitcode_owner, gitcode_repo)


def resolve_github_repo(mirror_map: MirrorMap, gitcode_repo: str) -> ReverseMapResult:
    cleaned = (gitcode_repo or "").strip().strip("/")
    if "/" not in cleaned:
        return ReverseMapResult(status="unmapped")
    owner, repo = cleaned.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        return ReverseMapResult(status="unmapped")

    matches = [
        github_key
        for github_key, target in mirror_map.entries.items()
        if target.gitcode_owner.lower() == owner.lower()
        and target.gitcode_repo.lower() == repo.lower()
    ]
    if len(matches) == 1:
        return ReverseMapResult(status="ok", github_repo=matches[0])
    if len(matches) > 1:
        return ReverseMapResult(status="ambiguous", candidates=tuple(sorted(matches)))
    if mirror_map.default is not None:
        default = mirror_map.default
        if (
            default.gitcode_owner.lower() == owner.lower()
            and default.gitcode_repo.lower() == repo.lower()
        ):
            # Legacy single-target mode: caller must supply default github repo via env.
            return ReverseMapResult(status="unmapped")
    return ReverseMapResult(status="unmapped")


def is_mapped_gitcode_repo(mirror_map: MirrorMap, gitcode_repo: str) -> bool:
    """True when ``gitcode_repo`` (``owner/repo``) is uniquely in ``BOT_MIRROR_MAP``."""
    return resolve_github_repo(mirror_map, gitcode_repo).status == "ok"
