"""Read Bot0 ``native_exports`` without importing Bot0 packages."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

from shared.config.mirror_map import optional_same_gitcode, optional_same_github
from shared.logging.console import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap

# Records that created a GitHub PR (skip failed / skipped-in-base without a PR).
_USABLE_EXPORT_STATUSES = frozenset({"succeeded", "merged"})


@dataclass(frozen=True)
class Bot0NativeExportMapping:
    gitcode_repo: str
    gitcode_mr: int
    github_repo: str
    github_pr: int


def _load_native_exports(path: Path, *, log_tag: str) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(log_tag, f"bot0 state read failed {path}: {exc}")
        return None
    if not isinstance(raw, dict):
        return None
    exports = raw.get("native_exports") or {}
    if not isinstance(exports, dict):
        return None
    return exports


def _mapping_from_item(item: dict[str, Any]) -> Optional[Bot0NativeExportMapping]:
    status = str(item.get("export_status") or "").strip().lower()
    if status and status not in _USABLE_EXPORT_STATUSES:
        return None
    gitcode_repo = str(item.get("gitcode_repo") or "").strip()
    github_repo = str(item.get("github_repo") or "").strip()
    try:
        gitcode_mr = int(item.get("merge_request_id") or 0)
        github_pr = int(item.get("github_pr_number") or 0)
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
    return Bot0NativeExportMapping(
        gitcode_repo=gitcode_repo,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        github_pr=github_pr,
    )


def lookup_github_pr_by_gitcode(
    path: Path,
    *,
    gitcode_repo: str,
    gitcode_mr: int,
    log_tag: str = "shared",
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot0NativeExportMapping]:
    """Return Bot0 native-export mapping for ``gitcode_repo#gitcode_mr``."""
    exports = _load_native_exports(path, log_tag=log_tag)
    if exports is None:
        return None

    want_repo = (gitcode_repo or "").strip()
    try:
        want_mr = int(gitcode_mr)
    except (TypeError, ValueError):
        return None
    if not want_repo or want_mr <= 0:
        return None

    for item in exports.values():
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


def lookup_gitcode_pr_by_github(
    path: Path,
    *,
    github_repo: str,
    github_pr: int,
    log_tag: str = "shared",
    mirror_map: "MirrorMap | None" = None,
) -> Optional[Bot0NativeExportMapping]:
    """Return Bot0 native-export mapping for ``github_repo#github_pr``."""
    exports = _load_native_exports(path, log_tag=log_tag)
    if exports is None:
        return None

    want_repo = (github_repo or "").strip()
    try:
        want_pr = int(github_pr)
    except (TypeError, ValueError):
        return None
    if not want_repo or want_pr <= 0:
        return None

    for item in exports.values():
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
