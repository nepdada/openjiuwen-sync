"""Read Bot4 state to map GitHub PRs ↔ GitCode MRs (no Bot4 import)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from shared.config.mirror_map import optional_same_github
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap


@dataclass(frozen=True)
class Bot4PrMapping:
    gitcode_repo: str
    gitcode_mr: int
    github_repo: str
    github_pr: int

    @property
    def gitcode_owner(self) -> str:
        return self.gitcode_repo.split("/", 1)[0]

    @property
    def gitcode_repo_name(self) -> str:
        return self.gitcode_repo.split("/", 1)[1]


def _load_bot4_mappings(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot1", f"bot4 state read failed {path}: {exc}")
        return None
    if not isinstance(raw, dict):
        return None
    mappings = raw.get("mappings") or {}
    if not isinstance(mappings, dict):
        return None
    return mappings


def _mapping_from_item(item: dict[str, Any]) -> Optional[Bot4PrMapping]:
    gitcode_repo = str(item.get("gitcode_repo") or "").strip()
    github_repo = str(item.get("github_repo") or "").strip()
    try:
        gitcode_mr = int(item.get("gitcode_mr") or 0)
        github_pr = int(item.get("github_pr") or 0)
    except (TypeError, ValueError):
        return None
    if (
        not gitcode_repo
        or "/" not in gitcode_repo
        or not github_repo
        or gitcode_mr <= 0
        or github_pr <= 0
    ):
        return None
    return Bot4PrMapping(
        gitcode_repo=gitcode_repo,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        github_pr=github_pr,
    )


def lookup_gitcode_pr_by_github(
    path: Path,
    *,
    github_repo: str,
    github_pr: int,
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot4PrMapping]:
    """Return the Bot4 mapping for ``github_repo#github_pr``, if present."""
    mappings = _load_bot4_mappings(path)
    if mappings is None:
        return None

    want_repo = (github_repo or "").strip()
    try:
        want_pr = int(github_pr)
    except (TypeError, ValueError):
        return None
    if not want_repo or want_pr <= 0:
        return None

    for item in mappings.values():
        if not isinstance(item, dict):
            continue
        mapped = _mapping_from_item(item)
        if mapped is None:
            continue
        if (
            optional_same_github(mirror_map, mapped.github_repo, want_repo)
            and mapped.github_pr == want_pr
        ):
            return mapped
    return None
