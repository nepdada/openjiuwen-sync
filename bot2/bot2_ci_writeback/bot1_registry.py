"""Read Bot 1 state to discover mirror GitCode PR numbers (no Bot 1 import)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from shared.config.mirror_map import MirrorMap, MirrorTarget, optional_same_gitcode, optional_same_github
from shared.logging.console import log


def load_bot1_last_head_sha(
    path: Path,
    target: MirrorTarget,
    gitcode_pr_number: int,
    *,
    mirror_map: MirrorMap | None = None,
) -> Optional[str]:
    """Return Bot 1 ``last_head_sha`` for a tracked GitCode MR, if recorded."""
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    for item in (raw.get("syncs") or {}).values():
        if not isinstance(item, dict):
            continue
        item_full = f"{item.get('gitcode_owner')}/{item.get('gitcode_repo')}"
        if not optional_same_gitcode(mirror_map, item_full, target.full_name):
            continue
        number = item.get("gitcode_pr_number")
        try:
            if int(number) != gitcode_pr_number:
                continue
        except (TypeError, ValueError):
            continue
        sha = str(item.get("last_head_sha") or "").strip()
        return sha or None
    return None


def load_gitcode_pr_numbers(
    path: Path,
    target: MirrorTarget,
    *,
    active_only: bool = True,
    quiet: bool = False,
    mirror_map: MirrorMap | None = None,
) -> list[int]:
    """Return GitCode PR numbers recorded by Bot 1 for ``target``."""
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot2", f"bot1 state read failed {path}: {exc}")
        return []

    numbers: set[int] = set()
    for item in (raw.get("syncs") or {}).values():
        if not isinstance(item, dict):
            continue
        if active_only and str(item.get("status") or "active") != "active":
            continue
        item_full = f"{item.get('gitcode_owner')}/{item.get('gitcode_repo')}"
        if not optional_same_gitcode(mirror_map, item_full, target.full_name):
            continue
        number = item.get("gitcode_pr_number")
        if number is None:
            continue
        try:
            numbers.add(int(number))
        except (TypeError, ValueError):
            continue

    if numbers and not quiet:
        scope = "active" if active_only else "all"
        log(
            "bot2",
            f"bot1 registry ({scope}) {target.gitcode_owner}/{target.gitcode_repo}: "
            f"{len(numbers)} gitcode PR(s) from {path}",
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
    """Return ``(gitcode_owner, gitcode_repo, gitcode_pr)`` for a GitHub PR from Bot 1 state."""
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
    for item in (raw.get("syncs") or {}).values():
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "active") != "active":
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
        owner = str(item.get("gitcode_owner") or "").strip()
        repo = str(item.get("gitcode_repo") or "").strip()
        number = item.get("gitcode_pr_number")
        if not owner or not repo or number is None:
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
