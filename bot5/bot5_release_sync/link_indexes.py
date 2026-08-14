"""Read-only Bot1 / Bot3 / Bot4 state indexes for release body link rewrite.

Copied from ``bot2_ci_writeback.sync.issue_links`` (file-backed indexes only;
no live Bot4 meta resolver — CronJob has no need to fetch PR bodies).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from shared.config.mirror_map import (
    optional_canonicalize_gitcode,
    optional_canonicalize_github,
)
from shared.cross_platform_links import (
    MappedGitcodeIssue,
    MappedGitcodePr,
    MappedGithubIssue,
    MappedGithubPr,
)

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap

__all__ = ["Bot1PrIndex", "Bot3IssueIndex", "Bot4PrIndex"]


class Bot3IssueIndex:
    """Read-only view of Bot3 ``bot3-issue-state.json`` issue mappings."""

    def __init__(
        self,
        path: Optional[Path],
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_gitcode: dict[tuple[str, int], MappedGithubIssue] = {}
        self._by_github: dict[tuple[str, int], MappedGitcodeIssue] = {}

    def lookup(self, gitcode_repo: str, number: int) -> Optional[MappedGithubIssue]:
        self._ensure_loaded()
        key = optional_canonicalize_gitcode(self._mirror_map, gitcode_repo)
        return self._by_gitcode.get((key, int(number)))

    def _ensure_loaded(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._mtime_ns = None
                self._by_gitcode = {}
                self._by_github = {}
            return

        mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
        with self._lock:
            if self._mtime_ns == mtime_ns:
                return
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._mtime_ns = mtime_ns
                self._by_gitcode = {}
                self._by_github = {}
                return
            issues = raw.get("issues") if isinstance(raw, dict) else None
            by_gc: dict[tuple[str, int], MappedGithubIssue] = {}
            by_gh: dict[tuple[str, int], MappedGitcodeIssue] = {}
            if isinstance(issues, dict):
                for item in issues.values():
                    if not isinstance(item, dict):
                        continue
                    gc_repo = str(item.get("gitcode_repo") or "").strip()
                    gh_repo = str(item.get("github_repo") or "").strip()
                    try:
                        gc_num = int(item.get("gitcode_issue_number") or 0)
                        gh_num = int(item.get("github_issue_number") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not gc_repo or gc_num <= 0 or not gh_repo or gh_num <= 0:
                        continue
                    gc_repo = optional_canonicalize_gitcode(self._mirror_map, gc_repo)
                    gh_repo = optional_canonicalize_github(self._mirror_map, gh_repo)
                    by_gc[(gc_repo, gc_num)] = MappedGithubIssue(
                        github_repo=gh_repo,
                        github_issue_number=gh_num,
                    )
                    by_gh[(gh_repo, gh_num)] = MappedGitcodeIssue(
                        gitcode_repo=gc_repo,
                        gitcode_issue_number=gc_num,
                    )
            self._by_gitcode = by_gc
            self._by_github = by_gh
            self._mtime_ns = mtime_ns


class Bot1PrIndex:
    """Read-only view of Bot1 ``bot1-state.json`` active PR→MR mappings."""

    def __init__(
        self,
        path: Optional[Path],
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}

    def lookup_by_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = optional_canonicalize_gitcode(self._mirror_map, gitcode_repo)
        return self._by_gitcode.get((key, int(number)))

    def _ensure_loaded(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._mtime_ns = None
                self._by_github = {}
                self._by_gitcode = {}
            return

        mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
        with self._lock:
            if self._mtime_ns == mtime_ns:
                return
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._mtime_ns = mtime_ns
                self._by_github = {}
                self._by_gitcode = {}
                return
            syncs = raw.get("syncs") if isinstance(raw, dict) else None
            by_gh: dict[tuple[str, int], MappedGitcodePr] = {}
            by_gc: dict[tuple[str, int], MappedGithubPr] = {}
            if isinstance(syncs, dict):
                for item in syncs.values():
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("status") or "active") != "active":
                        continue
                    gh_repo = str(item.get("github_repo") or "").strip()
                    owner = str(item.get("gitcode_owner") or "").strip()
                    repo = str(item.get("gitcode_repo") or "").strip()
                    try:
                        gh_pr = int(item.get("github_pr") or 0)
                        gc_pr = int(item.get("gitcode_pr_number") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not gh_repo or gh_pr <= 0 or not owner or not repo or gc_pr <= 0:
                        continue
                    gh_repo = optional_canonicalize_github(self._mirror_map, gh_repo)
                    gc_full = optional_canonicalize_gitcode(
                        self._mirror_map, f"{owner}/{repo}"
                    )
                    gc_owner, _, gc_name = gc_full.partition("/")
                    if not gc_owner or not gc_name:
                        gc_owner, gc_name = owner, repo
                    by_gh[(gh_repo, gh_pr)] = MappedGitcodePr(
                        gitcode_owner=gc_owner,
                        gitcode_repo=gc_name,
                        gitcode_pr_number=gc_pr,
                    )
                    by_gc[(gc_full, gc_pr)] = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=gh_pr,
                    )
            self._by_github = by_gh
            self._by_gitcode = by_gc
            self._mtime_ns = mtime_ns


class Bot4PrIndex:
    """Read-only view of Bot4 ``bot4-pr-state.json`` GitCode↔GitHub PR mappings."""

    def __init__(
        self,
        path: Optional[Path],
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}

    def lookup(self, gitcode_repo: str, number: int) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = optional_canonicalize_gitcode(self._mirror_map, gitcode_repo)
        return self._by_gitcode.get((key, int(number)))

    def _ensure_loaded(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
        except OSError:
            with self._lock:
                self._mtime_ns = None
                self._by_gitcode = {}
                self._by_github = {}
            return

        mtime_ns = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))
        with self._lock:
            if self._mtime_ns == mtime_ns:
                return
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._mtime_ns = mtime_ns
                self._by_gitcode = {}
                self._by_github = {}
                return
            mappings = raw.get("mappings") if isinstance(raw, dict) else None
            by_gc: dict[tuple[str, int], MappedGithubPr] = {}
            by_gh: dict[tuple[str, int], MappedGitcodePr] = {}
            if isinstance(mappings, dict):
                for item in mappings.values():
                    if not isinstance(item, dict):
                        continue
                    gc_repo = str(item.get("gitcode_repo") or "").strip()
                    gh_repo = str(item.get("github_repo") or "").strip()
                    try:
                        gc_mr = int(item.get("gitcode_mr") or 0)
                        gh_pr = int(item.get("github_pr") or 0)
                    except (TypeError, ValueError):
                        continue
                    if not gc_repo or gc_mr <= 0 or not gh_repo or gh_pr <= 0:
                        continue
                    if "/" not in gc_repo:
                        continue
                    owner, repo = gc_repo.split("/", 1)
                    owner, repo = owner.strip(), repo.strip()
                    if not owner or not repo:
                        continue
                    gc_repo = optional_canonicalize_gitcode(self._mirror_map, gc_repo)
                    gh_repo = optional_canonicalize_github(self._mirror_map, gh_repo)
                    owner, _, repo = gc_repo.partition("/")
                    by_gc[(gc_repo, gc_mr)] = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=gh_pr,
                    )
                    by_gh[(gh_repo, gh_pr)] = MappedGitcodePr(
                        gitcode_owner=owner,
                        gitcode_repo=repo,
                        gitcode_pr_number=gc_mr,
                    )
            self._by_gitcode = by_gc
            self._by_github = by_gh
            self._mtime_ns = mtime_ns
