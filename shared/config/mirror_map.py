"""GitHub repo → GitCode CI mirror repo mapping."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .env import strip_quotes


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


@dataclass(frozen=True)
class MirrorTarget:
    gitcode_owner: str
    gitcode_repo: str
    branch_owner: Optional[str] = None
    branch_repo: Optional[str] = None

    @property
    def full_name(self) -> str:
        return f"{self.gitcode_owner}/{self.gitcode_repo}"

    @property
    def branch_repo_owner(self) -> str:
        return self.branch_owner or self.gitcode_owner

    @property
    def branch_repo_name(self) -> str:
        return self.branch_repo or self.gitcode_repo

    @property
    def branch_full_name(self) -> str:
        return f"{self.branch_repo_owner}/{self.branch_repo_name}"

    @property
    def uses_external_branch_repo(self) -> bool:
        return self.branch_full_name != self.full_name


@dataclass(frozen=True)
class MirrorMap:
    """Maps ``github_org/repo`` to a GitCode mirror target.

    When ``default`` is set (legacy single-target mode), unlisted GitHub repos
    fall back to that one GitCode mirror. When ``default`` is None, only mapped
    repos are accepted.
    """

    entries: dict[str, MirrorTarget]
    default: Optional[MirrorTarget] = None

    def resolve(self, github_repo: str) -> Optional[MirrorTarget]:
        key = normalize_github_repo(github_repo)
        if key in self.entries:
            return self.entries[key]
        return self.default

    def unique_gitcode_targets(self) -> list[MirrorTarget]:
        seen: set[tuple[str, str]] = set()
        targets: list[MirrorTarget] = []
        for target in self.entries.values():
            key = (target.gitcode_owner, target.gitcode_repo)
            if key in seen:
                continue
            seen.add(key)
            targets.append(target)
        if self.default is not None:
            key = (self.default.gitcode_owner, self.default.gitcode_repo)
            if key not in seen:
                targets.append(self.default)
        return targets

    def mapped_github_repos(self) -> list[str]:
        return sorted(self.entries.keys())


def normalize_github_repo(full_name: str) -> str:
    return (full_name or "").strip().strip("/")


def parse_mirror_target(spec: str) -> MirrorTarget:
    """Parse ``gitcode_org/repo``."""
    cleaned = strip_quotes(spec.strip())
    if "/" not in cleaned:
        raise ValueError(f"invalid mirror target (expected org/repo): {spec!r}")
    owner, repo = cleaned.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        raise ValueError(f"invalid mirror target: {spec!r}")
    return MirrorTarget(gitcode_owner=owner, gitcode_repo=repo)


def parse_mirror_target_with_branch(spec: str) -> MirrorTarget:
    """Parse ``gitcode_org/mr_repo@branch_org/branch_repo`` or ``gitcode_org/repo``."""
    cleaned = strip_quotes(spec.strip())
    if "@" in cleaned:
        mr_spec, branch_spec = cleaned.rsplit("@", 1)
        mr = parse_mirror_target(mr_spec)
        branch = parse_mirror_target(branch_spec)
        return MirrorTarget(
            gitcode_owner=mr.gitcode_owner,
            gitcode_repo=mr.gitcode_repo,
            branch_owner=branch.gitcode_owner,
            branch_repo=branch.gitcode_repo,
        )
    return parse_mirror_target(cleaned)


def _apply_global_branch_repo(entries: dict[str, MirrorTarget]) -> dict[str, MirrorTarget]:
    raw = os.getenv("BOT1_MIRROR_BRANCH_REPO", "").strip()
    if not raw:
        return entries
    branch = parse_mirror_target(raw)
    updated: dict[str, MirrorTarget] = {}
    for key, target in entries.items():
        if target.uses_external_branch_repo:
            updated[key] = target
            continue
        updated[key] = MirrorTarget(
            gitcode_owner=target.gitcode_owner,
            gitcode_repo=target.gitcode_repo,
            branch_owner=branch.gitcode_owner,
            branch_repo=branch.gitcode_repo,
        )
    return updated


def parse_mirror_map_raw(raw: str) -> dict[str, MirrorTarget]:
    """Parse ``BOT_MIRROR_MAP`` value.

    Format (space-separated pairs)::

        github_org/repo:gitcode_org/gitcode_repo github_org/repo2:gitcode_org/repo2
    """
    mapping: dict[str, MirrorTarget] = {}
    for entry in (raw or "").split():
        entry = entry.strip()
        if not entry or ":" not in entry:
            continue
        github_repo, target_spec = entry.split(":", 1)
        github_key = normalize_github_repo(github_repo)
        if not github_key:
            continue
        mapping[github_key] = parse_mirror_target_with_branch(target_spec)
    return mapping


def parse_ci_mirror_from_prow(path: Path) -> dict[str, MirrorTarget]:
    """Parse optional ``ci_mirror:`` block from prow-config.yaml."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    mapping: dict[str, MirrorTarget] = {}
    in_block = False
    block_indent = 0

    for line in lines:
        if re.match(r"^\s*ci_mirror:\s*$", line):
            in_block = True
            block_indent = len(line) - len(line.lstrip(" "))
            continue
        if not in_block:
            continue
        if line.strip() and (len(line) - len(line.lstrip(" "))) <= block_indent:
            break
        match = re.match(r"^\s+([^#:\s][^:]*):\s*(.+?)\s*(#.*)?$", line)
        if not match:
            continue
        github_key = normalize_github_repo(strip_quotes(match.group(1)))
        target = parse_mirror_target_with_branch(strip_quotes(match.group(2)))
        if github_key:
            mapping[github_key] = target
    return mapping


def load_mirror_map(*, prow_path: Optional[Path] = None) -> MirrorMap:
    """Load mirror map from env and optional prow-config."""
    entries: dict[str, MirrorTarget] = {}

    env_raw = os.getenv("BOT_MIRROR_MAP", "").strip()
    if env_raw:
        entries.update(parse_mirror_map_raw(env_raw))

    prow = prow_path or Path(os.getenv("PROW_CONFIG", ""))
    if _safe_is_file(prow):
        for key, target in parse_ci_mirror_from_prow(prow).items():
            entries.setdefault(key, target)

    if entries:
        return MirrorMap(entries=_apply_global_branch_repo(entries), default=None)

    gitcode_owner = os.getenv("GITCODE_OWNER", "").strip()
    gitcode_repo = os.getenv("GITCODE_REPO", "").strip()
    if (not gitcode_owner or not gitcode_repo) and _safe_is_file(prow):
        from .prow import parse_prow_config

        _gh_org, gc_org, repos = parse_prow_config(prow)
        gitcode_owner = gitcode_owner or gc_org
        gitcode_repo = gitcode_repo or (repos[0] if repos else "")

    if gitcode_owner and gitcode_repo:
        default = MirrorTarget(gitcode_owner=gitcode_owner, gitcode_repo=gitcode_repo)
        applied = _apply_global_branch_repo({"__default__": default})
        return MirrorMap(entries={}, default=applied["__default__"])

    raise ValueError(
        "Configure BOT_MIRROR_MAP or GITCODE_OWNER/GITCODE_REPO (legacy single mirror)"
    )
