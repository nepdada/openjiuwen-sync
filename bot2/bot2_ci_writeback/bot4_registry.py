"""Read Bot 4 state to discover synced GitCode PR numbers (no Bot 4 import)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from shared.config.mirror_map import MirrorMap, MirrorTarget, optional_same_gitcode, optional_same_github
from shared.logging.console import log


def _split_gitcode_repo(gitcode_repo: str) -> Optional[tuple[str, str]]:
    text = (gitcode_repo or "").strip()
    if "/" not in text:
        return None
    owner, repo = text.split("/", 1)
    owner = owner.strip()
    repo = repo.strip()
    if not owner or not repo:
        return None
    return owner, repo


def load_gitcode_pr_numbers(
    path: Path,
    target: MirrorTarget,
    *,
    quiet: bool = False,
    backport_only: bool = False,
    active_only: bool = False,
    mirror_map: MirrorMap | None = None,
) -> list[int]:
    """Return GitCode MR numbers recorded by Bot 4 for ``target``.

    When ``backport_only`` is true, only mappings with ``backport_pr: true``
    are returned (Bot2 CLA reconcile). When ``active_only`` is true, skip
    ``status=merged`` rows.
    """
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot2", f"bot4 state read failed {path}: {exc}")
        return []

    numbers: set[int] = set()
    for item in (raw.get("mappings") or {}).values():
        if not isinstance(item, dict):
            continue
        split = _split_gitcode_repo(str(item.get("gitcode_repo") or ""))
        if split is None:
            continue
        owner, repo = split
        item_full = f"{owner}/{repo}"
        if not optional_same_gitcode(mirror_map, item_full, target.full_name):
            continue
        if backport_only and not bool(item.get("backport_pr")):
            continue
        if active_only:
            status = str(item.get("status") or "active").strip().lower() or "active"
            if status == "merged":
                continue
        number = item.get("gitcode_mr")
        if number is None:
            continue
        try:
            numbers.add(int(number))
        except (TypeError, ValueError):
            continue

    if numbers and not quiet:
        kind = "backport " if backport_only else ""
        log(
            "bot2",
            f"bot4 registry {target.gitcode_owner}/{target.gitcode_repo}: "
            f"{len(numbers)} {kind}gitcode PR(s) from {path}",
        )
    return sorted(numbers)


def find_gitcode_pr_for_github(
    path: Path,
    *,
    github_repo: str,
    github_pr: int,
    preferred_target: Optional[MirrorTarget] = None,
    mirror_map: MirrorMap | None = None,
) -> Optional[tuple[str, str, int]]:
    """Return ``(gitcode_owner, gitcode_repo, gitcode_mr)`` from Bot 4 state."""
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    want_repo = (github_repo or "").strip()
    try:
        want_pr = int(github_pr)
    except (TypeError, ValueError):
        return None

    matches: list[tuple[str, str, int]] = []
    for item in (raw.get("mappings") or {}).values():
        if not isinstance(item, dict):
            continue
        if not optional_same_github(
            mirror_map, str(item.get("github_repo") or "").strip(), want_repo
        ):
            continue
        try:
            if int(item.get("github_pr")) != want_pr:
                continue
        except (TypeError, ValueError):
            continue
        split = _split_gitcode_repo(str(item.get("gitcode_repo") or ""))
        if split is None:
            continue
        owner, repo = split
        number = item.get("gitcode_mr")
        if number is None:
            continue
        try:
            matches.append((owner, repo, int(number)))
        except (TypeError, ValueError):
            continue

    if not matches:
        return None
    if preferred_target is not None:
        for owner, repo, number in matches:
            if (
                owner == preferred_target.gitcode_owner
                and repo == preferred_target.gitcode_repo
            ):
                return owner, repo, number
    return matches[0]
