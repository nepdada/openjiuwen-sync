"""Read Bot1 state to map GitCode MRs → GitHub PRs (no Bot1 import)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

from shared.config.mirror_map import optional_same_gitcode
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


@dataclass(frozen=True)
class Bot1PrMapping:
    github_repo: str
    github_pr: int
    gitcode_repo: str
    gitcode_mr: int


def _load_bot1_syncs(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot4", f"bot1 state read failed {path}: {exc}")
        return None
    if not isinstance(raw, dict):
        return None
    syncs = raw.get("syncs") or {}
    if not isinstance(syncs, dict):
        return None
    return syncs


def _mapping_from_item(item: dict[str, Any]) -> Optional[Bot1PrMapping]:
    if str(item.get("status") or "active") != "active":
        return None
    github_repo = str(item.get("github_repo") or "").strip()
    owner = str(item.get("gitcode_owner") or "").strip()
    repo = str(item.get("gitcode_repo") or "").strip()
    try:
        github_pr = int(item.get("github_pr") or 0)
        gitcode_mr = int(item.get("gitcode_pr_number") or 0)
    except (TypeError, ValueError):
        return None
    if not github_repo or not owner or not repo or github_pr <= 0 or gitcode_mr <= 0:
        return None
    return Bot1PrMapping(
        github_repo=github_repo,
        github_pr=github_pr,
        gitcode_repo=f"{owner}/{repo}",
        gitcode_mr=gitcode_mr,
    )


def lookup_github_pr_by_gitcode(
    path: Path,
    *,
    gitcode_repo: str,
    gitcode_mr: int,
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot1PrMapping]:
    """Return the Bot1 mirror mapping for ``gitcode_repo#gitcode_mr``, if present."""
    syncs = _load_bot1_syncs(path)
    if syncs is None:
        return None

    want_repo = (gitcode_repo or "").strip()
    try:
        want_mr = int(gitcode_mr)
    except (TypeError, ValueError):
        return None
    if not want_repo or "/" not in want_repo or want_mr <= 0:
        return None

    for item in syncs.values():
        if not isinstance(item, dict):
            continue
        mapped = _mapping_from_item(item)
        if mapped is None:
            continue
        if (
            optional_same_gitcode(mirror_map, mapped.gitcode_repo, want_repo)
            and mapped.gitcode_mr == want_mr
        ):
            return mapped
    return None
