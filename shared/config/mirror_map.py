"""GitHub repo → GitCode CI mirror repo mapping."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional

from .env import strip_quotes
from .repo_aliases import RepoAliases, ReverseMapResult, build_repo_aliases, reverse_github_repo_from_map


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

  ``github_fork_repos`` maps upstream GitHub repos to fork repos used by Bot 0
  when exporting GitCode-native MRs (``upstream@fork_owner/fork_repo`` syntax
  or ``BOT0_NATIVE_PR_FORK_REPO``).
    """

    entries: dict[str, MirrorTarget]
    default: Optional[MirrorTarget] = None
    github_fork_repos: dict[str, str] = field(default_factory=dict)
    aliases: RepoAliases = field(default_factory=RepoAliases)

    @property
    def has_aliases(self) -> bool:
        return self.aliases.has_aliases

    def canonicalize_github(self, github_repo: str) -> str:
        key = normalize_github_repo(github_repo)
        return self.aliases.github_canonical.get(key, key)

    def canonicalize_gitcode(self, gitcode_repo: str) -> str:
        key = normalize_github_repo(gitcode_repo)
        if not key:
            return key
        mapped = self.aliases.gitcode_canonical.get(key.lower())
        if mapped:
            return mapped
        if not self.involved_gitcode(key):
            return key
        for target in self.unique_gitcode_targets():
            if target.full_name.lower() == key.lower():
                return target.full_name
        if self.default is not None and self.default.full_name.lower() == key.lower():
            return self.default.full_name
        return key

    def involved_github(self, github_repo: str) -> bool:
        if not self.aliases.has_aliases:
            return False
        key = normalize_github_repo(github_repo)
        return key in self.aliases.github_involved

    def involved_gitcode(self, gitcode_repo: str) -> bool:
        if not self.aliases.has_aliases:
            return False
        key = normalize_github_repo(gitcode_repo)
        return key.lower() in self.aliases.gitcode_involved

    def lookup_names_github(self, github_repo: str) -> tuple[str, ...]:
        key = self.canonicalize_github(github_repo)
        names = self.aliases.github_lookup.get(key)
        if names:
            return names
        return (key,)

    def lookup_names_gitcode(self, gitcode_repo: str) -> tuple[str, ...]:
        key = self.canonicalize_gitcode(gitcode_repo)
        names = self.aliases.gitcode_lookup.get(key)
        if names:
            return names
        return (key,)

    def same_github(self, left: str, right: str) -> bool:
        return self.canonicalize_github(left) == self.canonicalize_github(right)

    def same_gitcode(self, left: str, right: str) -> bool:
        return (
            self.canonicalize_gitcode(left).lower()
            == self.canonicalize_gitcode(right).lower()
        )

    def reverse_github_repo(self, gitcode_repo: str) -> ReverseMapResult:
        return reverse_github_repo_from_map(self, gitcode_repo)

    def resolve(self, github_repo: str) -> Optional[MirrorTarget]:
        key = self.canonicalize_github(github_repo)
        if key in self.entries:
            return self.entries[key]
        return self.default

    def resolve_github_fork(self, github_repo: str) -> Optional[str]:
        key = self.canonicalize_github(github_repo)
        if key in self.github_fork_repos:
            return self.github_fork_repos[key]
        if self.default is not None:
            return self.github_fork_repos.get("__default__")
        return None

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

    def resolve_gitcode_target(
        self, gitcode_owner: str, gitcode_repo: str
    ) -> Optional[MirrorTarget]:
        """Find mapped target by GitCode MR repo, preserving ``@branch_repo``.

        Webhook paths often only know ``owner/repo`` from the payload; rebuilding
        ``MirrorTarget(owner, repo)`` drops the external branch repo and causes
        tip lookups in the wrong place.
        """
        owner = (gitcode_owner or "").strip()
        repo = (gitcode_repo or "").strip()
        if not owner or not repo:
            return None
        canonical = self.canonicalize_gitcode(f"{owner}/{repo}")
        if "/" in canonical:
            owner, repo = canonical.split("/", 1)
        owner_l, repo_l = owner.lower(), repo.lower()
        for target in self.unique_gitcode_targets():
            if (
                target.gitcode_owner.lower() == owner_l
                and target.gitcode_repo.lower() == repo_l
            ):
                return target
        return None

    def mapped_github_repos(self) -> list[str]:
        return sorted(self.entries.keys())


def optional_same_github(mirror_map: Optional["MirrorMap"], left: str, right: str) -> bool:
    if mirror_map is None:
        return left == right
    return mirror_map.same_github(left, right)


def optional_same_gitcode(mirror_map: Optional["MirrorMap"], left: str, right: str) -> bool:
    if mirror_map is None:
        return left == right
    return mirror_map.same_gitcode(left, right)


def optional_canonicalize_github(
    mirror_map: Optional["MirrorMap"], github_repo: str
) -> str:
    key = normalize_github_repo(github_repo)
    if mirror_map is None:
        return key
    return mirror_map.canonicalize_github(key)


def optional_canonicalize_gitcode(
    mirror_map: Optional["MirrorMap"], gitcode_repo: str
) -> str:
    key = normalize_github_repo(gitcode_repo)
    if mirror_map is None:
        return key
    return mirror_map.canonicalize_gitcode(key)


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


def _apply_global_github_fork_repo(
    entries: dict[str, MirrorTarget],
    forks: dict[str, str],
) -> dict[str, str]:
    raw = os.getenv("BOT0_NATIVE_PR_FORK_REPO", "").strip()
    if not raw:
        return forks
    fork_full = normalize_github_repo(raw)
    if "/" not in fork_full:
        raise ValueError(f"invalid BOT0_NATIVE_PR_FORK_REPO (expected org/repo): {raw!r}")
    updated = dict(forks)
    for github_key in entries:
        updated.setdefault(github_key, fork_full)
    return updated


def parse_github_repo_with_fork(spec: str) -> tuple[str, Optional[str]]:
    """Parse ``upstream_org/repo@fork_org/fork_repo`` or ``upstream_org/repo``."""
    cleaned = strip_quotes(spec.strip())
    if "@" not in cleaned:
        return normalize_github_repo(cleaned), None
    upstream_spec, fork_spec = cleaned.rsplit("@", 1)
    upstream = normalize_github_repo(upstream_spec)
    fork = normalize_github_repo(fork_spec)
    if not upstream or not fork:
        raise ValueError(f"invalid github repo mapping: {spec!r}")
    return upstream, fork


def parse_mirror_map_raw(raw: str) -> tuple[dict[str, MirrorTarget], dict[str, str]]:
    """Parse ``BOT_MIRROR_MAP`` value.

    Format (space-separated pairs)::

        github_org/repo:gitcode_org/gitcode_repo github_org/repo2:gitcode_org/repo2

    GitHub upstream may include an export fork repo::

        github_org/upstream@fork_org/fork_repo:gitcode_org/gitcode_repo
    """
    mapping: dict[str, MirrorTarget] = {}
    forks: dict[str, str] = {}
    for entry in (raw or "").split():
        entry = entry.strip()
        if not entry or ":" not in entry:
            continue
        github_repo, target_spec = entry.split(":", 1)
        github_key, fork_full = parse_github_repo_with_fork(github_repo)
        if not github_key:
            continue
        mapping[github_key] = parse_mirror_target_with_branch(target_spec)
        if fork_full:
            forks[github_key] = fork_full
    return mapping, forks


def load_mirror_map() -> MirrorMap:
    """Load mirror map from env only (never reads ``PROW_CONFIG`` / prow YAML).

    Preference order:
    1. ``BOT_MIRROR_MAP``
    2. Legacy single target ``GITCODE_OWNER`` + ``GITCODE_REPO``
    """
    entries: dict[str, MirrorTarget] = {}
    github_forks: dict[str, str] = {}

    env_raw = os.getenv("BOT_MIRROR_MAP", "").strip()
    if env_raw:
        parsed_entries, parsed_forks = parse_mirror_map_raw(env_raw)
        entries.update(parsed_entries)
        github_forks.update(parsed_forks)

    alias_raw = os.getenv("BOT_REPO_ALIASES", "").strip()

    if entries:
        applied_entries = _apply_global_branch_repo(entries)
        applied_forks = _apply_global_github_fork_repo(applied_entries, github_forks)
        aliases = build_repo_aliases(
            entries=applied_entries, default=None, raw=alias_raw
        )
        return MirrorMap(
            entries=applied_entries,
            default=None,
            github_fork_repos=applied_forks,
            aliases=aliases,
        )

    gitcode_owner = os.getenv("GITCODE_OWNER", "").strip()
    gitcode_repo = os.getenv("GITCODE_REPO", "").strip()
    if gitcode_owner and gitcode_repo:
        default = MirrorTarget(gitcode_owner=gitcode_owner, gitcode_repo=gitcode_repo)
        applied = _apply_global_branch_repo({"__default__": default})
        forks = _apply_global_github_fork_repo(applied, {})
        aliases = build_repo_aliases(
            entries={}, default=applied["__default__"], raw=alias_raw
        )
        return MirrorMap(
            entries={},
            default=applied["__default__"],
            github_fork_repos=forks,
            aliases=aliases,
        )

    raise ValueError(
        "Configure BOT_MIRROR_MAP (or GITCODE_OWNER/GITCODE_REPO for legacy single mirror)"
    )
