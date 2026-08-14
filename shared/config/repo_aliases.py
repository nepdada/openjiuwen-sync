"""Former-name aliases for GitHub / GitCode repos (lookup only, not extra map entries)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Optional

from .env import strip_quotes

if TYPE_CHECKING:
    from .mirror_map import MirrorMap, MirrorTarget


@dataclass(frozen=True)
class ReverseMapResult:
    status: Literal["ok", "unmapped", "ambiguous"]
    github_repo: str = ""
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepoAliases:
    github_canonical: dict[str, str] = field(default_factory=dict)
    gitcode_canonical: dict[str, str] = field(default_factory=dict)
    github_lookup: dict[str, tuple[str, ...]] = field(default_factory=dict)
    gitcode_lookup: dict[str, tuple[str, ...]] = field(default_factory=dict)
    github_involved: frozenset[str] = field(default_factory=frozenset)
    gitcode_involved: frozenset[str] = field(default_factory=frozenset)

    @property
    def has_aliases(self) -> bool:
        return bool(self.github_involved or self.gitcode_involved)


def _norm_pair_name(value: str) -> str:
    return (value or "").strip().strip("/").strip()


def parse_repo_alias_pairs(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen_old: dict[str, str] = {}
    for entry in (raw or "").split():
        entry = entry.strip()
        if not entry:
            continue
        if "=" not in entry:
            raise ValueError(
                f"invalid BOT_REPO_ALIASES entry (expected old=new): {entry!r}"
            )
        old_spec, new_spec = entry.split("=", 1)
        old = _norm_pair_name(strip_quotes(old_spec))
        new = _norm_pair_name(strip_quotes(new_spec))
        if not old or not new or "/" not in old or "/" not in new:
            raise ValueError(
                f"invalid BOT_REPO_ALIASES entry (expected org/repo): {entry!r}"
            )
        if old in seen_old and seen_old[old] != new:
            raise ValueError(
                f"BOT_REPO_ALIASES maps {old!r} to two canonical names: "
                f"{seen_old[old]!r} and {new!r}"
            )
        seen_old[old] = new
        if old != new:
            pairs.append((old, new))
    return pairs


def _pair_follow(pairs: dict[str, str], name: str) -> str | None:
    if name in pairs:
        return pairs[name]
    name_l = name.lower()
    for key, value in pairs.items():
        if key.lower() == name_l:
            return value
    return None


def _walk_terminal(
    start: str,
    pairs: dict[str, str],
    github_canonicals: set[str],
    gitcode_by_lower: dict[str, str],
) -> tuple[str, str]:
    seen: set[str] = set()
    current = start
    while True:
        if current in github_canonicals:
            return "github", current
        gitcode = gitcode_by_lower.get(current.lower())
        if gitcode is not None:
            return "gitcode", gitcode
        key = current.lower()
        if key in seen:
            raise ValueError(f"BOT_REPO_ALIASES cycle involving {start!r}")
        seen.add(key)
        nxt = _pair_follow(pairs, current)
        if nxt is None:
            raise ValueError(
                f"BOT_REPO_ALIASES {start!r} does not resolve to a known "
                f"BOT_MIRROR_MAP canonical (unknown target)"
            )
        current = nxt


def build_repo_aliases(
    *,
    entries: dict[str, "MirrorTarget"],
    default: Optional["MirrorTarget"],
    raw: str,
) -> RepoAliases:
    pairs_list = parse_repo_alias_pairs(raw)
    if not pairs_list:
        return RepoAliases()

    github_canonicals = set(entries.keys())
    gitcode_by_lower: dict[str, str] = {}
    for target in entries.values():
        gitcode_by_lower[target.full_name.lower()] = target.full_name
    if default is not None:
        gitcode_by_lower[default.full_name.lower()] = default.full_name

    pair_map = dict(pairs_list)
    github_to_canonical: dict[str, str] = {}
    gitcode_to_canonical: dict[str, str] = {}

    for old, _new in pairs_list:
        side, terminal = _walk_terminal(
            old, pair_map, github_canonicals, gitcode_by_lower
        )
        if side == "github":
            prior = github_to_canonical.get(old)
            if prior is not None and prior != terminal:
                raise ValueError(
                    f"BOT_REPO_ALIASES maps {old!r} to two canonical names: "
                    f"{prior!r} and {terminal!r}"
                )
            github_to_canonical[old] = terminal
        else:
            prior = gitcode_to_canonical.get(old.lower())
            if prior is not None and prior != terminal:
                raise ValueError(
                    f"BOT_REPO_ALIASES maps {old!r} to two canonical names: "
                    f"{prior!r} and {terminal!r}"
                )
            gitcode_to_canonical[old] = terminal

    github_lookup: dict[str, list[str]] = {}
    for alias, canonical in github_to_canonical.items():
        names = github_lookup.setdefault(canonical, [canonical])
        if alias not in names:
            names.append(alias)

    gitcode_lookup: dict[str, list[str]] = {}
    for alias, canonical in gitcode_to_canonical.items():
        names = gitcode_lookup.setdefault(canonical, [canonical])
        if alias not in names:
            names.append(alias)

    github_involved = frozenset(github_to_canonical) | frozenset(github_lookup)
    gitcode_involved = frozenset(
        name.lower() for name in list(gitcode_to_canonical) + list(gitcode_lookup)
    )

    return RepoAliases(
        github_canonical=github_to_canonical,
        gitcode_canonical={key.lower(): value for key, value in gitcode_to_canonical.items()},
        github_lookup={key: tuple(value) for key, value in github_lookup.items()},
        gitcode_lookup={key: tuple(value) for key, value in gitcode_lookup.items()},
        github_involved=github_involved,
        gitcode_involved=gitcode_involved,
    )


def reverse_github_repo_from_map(
    mirror_map: "MirrorMap", gitcode_repo: str
) -> ReverseMapResult:
    cleaned = (gitcode_repo or "").strip().strip("/")
    if "/" not in cleaned:
        return ReverseMapResult(status="unmapped")
    canonical = mirror_map.canonicalize_gitcode(cleaned)
    owner, repo = canonical.split("/", 1)
    owner_l, repo_l = owner.lower(), repo.lower()
    matches = [
        github_key
        for github_key, target in mirror_map.entries.items()
        if target.gitcode_owner.lower() == owner_l
        and target.gitcode_repo.lower() == repo_l
    ]
    if len(matches) == 1:
        return ReverseMapResult(status="ok", github_repo=matches[0])
    if len(matches) > 1:
        return ReverseMapResult(status="ambiguous", candidates=tuple(sorted(matches)))
    return ReverseMapResult(status="unmapped")
