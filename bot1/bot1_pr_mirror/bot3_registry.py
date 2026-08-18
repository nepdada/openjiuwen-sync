"""Read Bot 3 state to map issues between GitHub and GitCode (no Bot 3 import)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from shared.config.mirror_map import optional_same_gitcode, optional_same_github
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


@dataclass(frozen=True)
class Bot3IssueMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    github_repo: str
    github_issue_number: int


def _github_issue_index_key(github_repo: str, github_issue_number: int) -> str:
    return f"{github_repo}#{github_issue_number}"


def _gitcode_issue_key(gitcode_repo: str, gitcode_issue_number: int) -> str:
    return f"{gitcode_repo}#{gitcode_issue_number}"


def _load_bot3_issues(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot1", f"bot3 state read failed {path}: {exc}")
        return None
    if not isinstance(raw, dict):
        return None
    issues = raw.get("issues") or {}
    if not isinstance(issues, dict):
        return None
    return {"raw": raw, "issues": issues}


def _mapping_from_item(item: dict[str, Any]) -> Optional[Bot3IssueMapping]:
    gitcode_repo = str(item.get("gitcode_repo") or "").strip()
    github_repo = str(item.get("github_repo") or "").strip()
    try:
        gitcode_issue_number = int(item.get("gitcode_issue_number"))
        github_issue_number = int(item.get("github_issue_number"))
    except (TypeError, ValueError):
        return None
    if not gitcode_repo or not github_repo:
        return None
    return Bot3IssueMapping(
        gitcode_repo=gitcode_repo,
        gitcode_issue_number=gitcode_issue_number,
        github_repo=github_repo,
        github_issue_number=github_issue_number,
    )


def lookup_gitcode_issue_by_github(
    path: Path,
    *,
    github_repo: str,
    github_issue_number: int,
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot3IssueMapping]:
    """Return the Bot3 mapping for ``github_repo#github_issue_number``, if present."""
    loaded = _load_bot3_issues(path)
    if loaded is None:
        return None

    want_repo = (github_repo or "").strip()
    try:
        want_issue = int(github_issue_number)
    except (TypeError, ValueError):
        return None
    if not want_repo:
        return None

    raw = loaded["raw"]
    issues = loaded["issues"]

    index = raw.get("github_issue_index") or {}
    primary_key = None
    if isinstance(index, dict):
        names = (want_repo,)
        if mirror_map is not None and mirror_map.involved_github(want_repo):
            names = mirror_map.lookup_names_github(want_repo)
        for name in names:
            primary_key = index.get(_github_issue_index_key(name, want_issue))
            if primary_key:
                break

    if not primary_key:
        for key, item in issues.items():
            if not isinstance(item, dict):
                continue
            stored = str(item.get("github_repo") or "").strip()
            if not optional_same_github(mirror_map, stored, want_repo):
                continue
            try:
                if int(item.get("github_issue_number")) != want_issue:
                    continue
            except (TypeError, ValueError):
                continue
            primary_key = key
            break

    if not primary_key:
        return None
    item = issues.get(primary_key)
    if not isinstance(item, dict):
        return None
    return _mapping_from_item(item)


def lookup_github_issue_by_gitcode(
    path: Path,
    *,
    gitcode_repo: str,
    gitcode_issue_number: int,
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot3IssueMapping]:
    """Return the Bot3 mapping for ``gitcode_repo#gitcode_issue_number``, if present."""
    loaded = _load_bot3_issues(path)
    if loaded is None:
        return None

    want_repo = (gitcode_repo or "").strip()
    try:
        want_issue = int(gitcode_issue_number)
    except (TypeError, ValueError):
        return None
    if not want_repo:
        return None

    issues = loaded["issues"]
    names = (want_repo,)
    if mirror_map is not None and mirror_map.involved_gitcode(want_repo):
        names = mirror_map.lookup_names_gitcode(want_repo)
    item = None
    for name in names:
        candidate = issues.get(_gitcode_issue_key(name, want_issue))
        if isinstance(candidate, dict):
            item = candidate
            break

    if not isinstance(item, dict):
        item = None
        for _key, candidate in issues.items():
            if not isinstance(candidate, dict):
                continue
            stored = str(candidate.get("gitcode_repo") or "").strip()
            if not optional_same_gitcode(mirror_map, stored, want_repo):
                continue
            try:
                if int(candidate.get("gitcode_issue_number")) != want_issue:
                    continue
            except (TypeError, ValueError):
                continue
            item = candidate
            break

    if not isinstance(item, dict):
        return None
    return _mapping_from_item(item)
