"""Read Bot 3 state to map GitHub issues to GitCode issues (no Bot 3 import)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.logging.console import log


@dataclass(frozen=True)
class Bot3IssueMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    github_repo: str
    github_issue_number: int


def _github_issue_index_key(github_repo: str, github_issue_number: int) -> str:
    return f"{github_repo}#{github_issue_number}"


def lookup_gitcode_issue_by_github(
    path: Path,
    *,
    github_repo: str,
    github_issue_number: int,
) -> Optional[Bot3IssueMapping]:
    """Return the Bot3 mapping for ``github_repo#github_issue_number``, if present."""
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log("bot1", f"bot3 state read failed {path}: {exc}")
        return None
    if not isinstance(raw, dict):
        return None

    want_repo = (github_repo or "").strip()
    try:
        want_issue = int(github_issue_number)
    except (TypeError, ValueError):
        return None
    if not want_repo:
        return None

    issues = raw.get("issues") or {}
    if not isinstance(issues, dict):
        return None

    index = raw.get("github_issue_index") or {}
    primary_key = None
    if isinstance(index, dict):
        primary_key = index.get(_github_issue_index_key(want_repo, want_issue))

    if not primary_key:
        for key, item in issues.items():
            if not isinstance(item, dict):
                continue
            if str(item.get("github_repo") or "").strip() != want_repo:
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

    gitcode_repo = str(item.get("gitcode_repo") or "").strip()
    try:
        gitcode_issue_number = int(item.get("gitcode_issue_number"))
    except (TypeError, ValueError):
        return None
    if not gitcode_repo:
        return None

    return Bot3IssueMapping(
        gitcode_repo=gitcode_repo,
        gitcode_issue_number=gitcode_issue_number,
        github_repo=want_repo,
        github_issue_number=want_issue,
    )
