"""Rewrite cross-platform issue/PR refs using Bot3 / Bot1 mappings.

Pure rewrite helpers live in ``shared.cross_platform_links``; this module keeps
Bot2 state indexes / meta resolvers and re-exports the shared API for callers.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable, Optional

from shared.bot4_pr_sync import parse_bot4_meta
from shared.cross_platform_links import (
    GitcodeLookupFn,
    GitcodePrLookupFn,
    GithubLookupFn,
    MappedGitcodeIssue,
    MappedGitcodePr,
    MappedGithubIssue,
    MappedGithubPr,
    PrLookupFn,
    compose_gitcode_pr_lookups,
    compose_github_pr_lookups,
    prepare_gitcode_to_github_body,
    rewrite_gitcode_issue_links,
    rewrite_github_issue_refs,
)
from shared.gitcode_comments.format import META_START

__all__ = [
    "Bot1PrIndex",
    "Bot3IssueIndex",
    "Bot4MetaPrResolver",
    "Bot4PrIndex",
    "GitcodeLookupFn",
    "GitcodePrLookupFn",
    "GithubLookupFn",
    "MappedGitcodeIssue",
    "MappedGitcodePr",
    "MappedGithubIssue",
    "MappedGithubPr",
    "PrLookupFn",
    "compose_gitcode_pr_lookups",
    "compose_github_pr_lookups",
    "format_github_forward_comment",
    "rewrite_gitcode_issue_links",
    "rewrite_github_issue_refs",
]


def format_github_forward_comment(
    *,
    head_sha: str,
    body: str,
    stale: bool,
    github_repo: str,
    issue_index: Optional["Bot3IssueIndex"] = None,
    pr_index: Optional["Bot1PrIndex"] = None,
    bot4_pr_index: Optional["Bot4PrIndex"] = None,
    bot4_meta_resolver: Optional["Bot4MetaPrResolver"] = None,
) -> str:
    """GitCode→GitHub body: neutralize bare ``#N``, then rewrite mapped issue/PR links.

    Neutralize runs first so unmapped bare hashes do not autolink; rewrite runs
    after so mapped refs stay as real ``#N`` / ``owner/repo#N`` autolinks.
    """
    pr_lookup = compose_gitcode_pr_lookups(
        None if pr_index is None else pr_index.lookup_by_gitcode,
        None if bot4_pr_index is None else bot4_pr_index.lookup,
        None if bot4_meta_resolver is None else bot4_meta_resolver.lookup,
    )
    rewritten = prepare_gitcode_to_github_body(
        body,
        github_repo=github_repo,
        lookup=None if issue_index is None else issue_index.lookup,
        pr_lookup=pr_lookup,
    )
    lines = [META_START, f"head_sha: `{head_sha}`"]
    if stale:
        lines.append(
            "_Stale: GitHub PR head has moved on; "
            "preserving this CI result without changing `ci-pipeline-running`._"
        )
    lines.append("")
    lines.append(rewritten)
    return "\n".join(lines)


class Bot3IssueIndex:
    """Read-only view of Bot3 ``bot3-issue-state.json`` issue mappings."""

    def __init__(self, path: Optional[Path]) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_gitcode: dict[tuple[str, int], MappedGithubIssue] = {}
        self._by_github: dict[tuple[str, int], MappedGitcodeIssue] = {}

    def lookup(self, gitcode_repo: str, number: int) -> Optional[MappedGithubIssue]:
        self._ensure_loaded()
        key = ((gitcode_repo or "").strip(), int(number))
        return self._by_gitcode.get(key)

    def lookup_by_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodeIssue]:
        self._ensure_loaded()
        key = ((github_repo or "").strip(), int(number))
        return self._by_github.get(key)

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

    def __init__(self, path: Optional[Path]) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}

    def lookup(self, github_repo: str, number: int) -> Optional[MappedGitcodePr]:
        self._ensure_loaded()
        key = ((github_repo or "").strip(), int(number))
        return self._by_github.get(key)

    def lookup_by_gitcode(
        self, gitcode_repo: str, number: int
    ) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = ((gitcode_repo or "").strip(), int(number))
        return self._by_gitcode.get(key)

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
                    by_gh[(gh_repo, gh_pr)] = MappedGitcodePr(
                        gitcode_owner=owner,
                        gitcode_repo=repo,
                        gitcode_pr_number=gc_pr,
                    )
                    by_gc[(f"{owner}/{repo}", gc_pr)] = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=gh_pr,
                    )
            self._by_github = by_gh
            self._by_gitcode = by_gc
            self._mtime_ns = mtime_ns


class Bot4PrIndex:
    """Read-only view of Bot4 ``bot4-pr-state.json`` GitCode↔GitHub PR mappings."""

    def __init__(self, path: Optional[Path]) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._mtime_ns: Optional[int] = None
        self._by_gitcode: dict[tuple[str, int], MappedGithubPr] = {}
        self._by_github: dict[tuple[str, int], MappedGitcodePr] = {}

    def lookup(self, gitcode_repo: str, number: int) -> Optional[MappedGithubPr]:
        self._ensure_loaded()
        key = ((gitcode_repo or "").strip(), int(number))
        return self._by_gitcode.get(key)

    def lookup_by_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodePr]:
        self._ensure_loaded()
        key = ((github_repo or "").strip(), int(number))
        return self._by_github.get(key)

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


class Bot4MetaPrResolver:
    """Fallback PR mapping by reading ``bot4-pr-sync-meta`` from live PR/MR bodies.

    Used when Bot4 state no longer has the row (e.g. after GitCode merge).
    Results (including misses) are cached for the process lifetime.
    """

    def __init__(
        self,
        *,
        fetch_github_pr_body: Optional[Callable[[str, int], Optional[str]]] = None,
        fetch_gitcode_pr_body: Optional[Callable[[str, int], Optional[str]]] = None,
    ) -> None:
        self._fetch_github = fetch_github_pr_body
        self._fetch_gitcode = fetch_gitcode_pr_body
        self._lock = threading.Lock()
        self._by_github: dict[tuple[str, int], Optional[MappedGitcodePr]] = {}
        self._by_gitcode: dict[tuple[str, int], Optional[MappedGithubPr]] = {}

    def lookup_by_github(
        self, github_repo: str, number: int
    ) -> Optional[MappedGitcodePr]:
        if self._fetch_github is None:
            return None
        key = ((github_repo or "").strip(), int(number))
        with self._lock:
            if key in self._by_github:
                return self._by_github[key]
        mapped: Optional[MappedGitcodePr] = None
        try:
            body = self._fetch_github(key[0], key[1])
        except Exception:
            body = None
        if body:
            meta = parse_bot4_meta(body)
            if meta is not None and meta.github_pr == key[1]:
                gc = (meta.gitcode_repo or "").strip()
                if "/" in gc:
                    owner, repo = gc.split("/", 1)
                    owner, repo = owner.strip(), repo.strip()
                    if owner and repo and meta.gitcode_mr > 0:
                        mapped = MappedGitcodePr(
                            gitcode_owner=owner,
                            gitcode_repo=repo,
                            gitcode_pr_number=meta.gitcode_mr,
                        )
        with self._lock:
            self._by_github[key] = mapped
            if mapped is not None:
                self._by_gitcode[
                    (
                        f"{mapped.gitcode_owner}/{mapped.gitcode_repo}",
                        mapped.gitcode_pr_number,
                    )
                ] = MappedGithubPr(github_repo=key[0], github_pr=key[1])
        return mapped

    def lookup(self, gitcode_repo: str, number: int) -> Optional[MappedGithubPr]:
        if self._fetch_gitcode is None:
            return None
        key = ((gitcode_repo or "").strip(), int(number))
        with self._lock:
            if key in self._by_gitcode:
                return self._by_gitcode[key]
        mapped: Optional[MappedGithubPr] = None
        try:
            body = self._fetch_gitcode(key[0], key[1])
        except Exception:
            body = None
        if body:
            meta = parse_bot4_meta(body)
            if meta is not None and meta.gitcode_mr == key[1]:
                gh_repo = (meta.github_repo or "").strip()
                if gh_repo and meta.github_pr > 0:
                    mapped = MappedGithubPr(
                        github_repo=gh_repo,
                        github_pr=meta.github_pr,
                    )
        with self._lock:
            self._by_gitcode[key] = mapped
            if mapped is not None and "/" in key[0]:
                owner, repo = key[0].split("/", 1)
                self._by_github[(mapped.github_repo, mapped.github_pr)] = MappedGitcodePr(
                    gitcode_owner=owner,
                    gitcode_repo=repo,
                    gitcode_pr_number=key[1],
                )
        return mapped
