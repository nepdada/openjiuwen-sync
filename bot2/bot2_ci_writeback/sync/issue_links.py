"""Rewrite cross-platform issue/PR refs using Bot3 / Bot1 mappings."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from shared.bot4_pr_sync import parse_bot4_meta
from shared.gitcode_comments.format import (
    META_START,
    neutralize_github_hash_autolinks,
)

# [#18](https://gitcode.com/openJiuwen/test-sync/issues/18)
_GITCODE_ISSUE_LINK_RE = re.compile(
    r"\[#(\d+)\]\("
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/issues/(\d+)"
    r"\)",
    re.IGNORECASE,
)

# [!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)
_GITCODE_MR_BANG_MD_RE = re.compile(
    r"\[!(\d+)\]\("
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/merge_requests/(\d+)"
    r"\)",
    re.IGNORECASE,
)

# [#9](https://gitcode.com/openJiuwen/test-sync/pulls/9) or /pull/9 or /merge_requests/9
_GITCODE_PR_HASH_MD_RE = re.compile(
    r"\[#(\d+)\]\("
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/(?:pulls|pull|merge_requests)/(\d+)"
    r"\)",
    re.IGNORECASE,
)

# https://gitcode.com/owner/repo/merge_requests/70
_GITCODE_MR_URL_RE = re.compile(
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/merge_requests/(\d+)/?",
    re.IGNORECASE,
)

# https://gitcode.com/owner/repo/pulls/9  (and /pull/9)
_GITCODE_PULLS_URL_RE = re.compile(
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/(?:pulls|pull)/(\d+)/?",
    re.IGNORECASE,
)

# [#42](https://github.com/openJiuwen-ai/test-sync/issues/42)
_GITHUB_ISSUE_MD_LINK_RE = re.compile(
    r"\[#(\d+)\]\("
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/issues/(\d+)"
    r"\)",
    re.IGNORECASE,
)

# [#7](https://github.com/openJiuwen-ai/test-sync/pull/7)
_GITHUB_PULL_MD_LINK_RE = re.compile(
    r"\[#(\d+)\]\("
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/pull/(\d+)"
    r"\)",
    re.IGNORECASE,
)

# https://github.com/owner/repo/issues/42
_GITHUB_ISSUE_URL_RE = re.compile(
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/issues/(\d+)/?",
    re.IGNORECASE,
)

# https://github.com/owner/repo/pull/7
_GITHUB_PULL_URL_RE = re.compile(
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/pull/(\d+)/?",
    re.IGNORECASE,
)

_QUALIFIED_HASH_RE = re.compile(
    r"(?<![\w/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)(?!\d)"
)
_BARE_HASH_RE = re.compile(r"(?<![\w=/&])#(\d+)(?!\d)")

_FENCED_BLOCK_RE = re.compile(r"(```[\s\S]*?```)", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(`[^`\n]+`)")
_MARKDOWN_LINK_RE = re.compile(r"(\[[^\]]*\]\([^)]*\))")

GitcodeLookupFn = Callable[[str, int], Optional["MappedGithubIssue"]]
GithubLookupFn = Callable[[str, int], Optional["MappedGitcodeIssue"]]
PrLookupFn = Callable[[str, int], Optional["MappedGitcodePr"]]
GitcodePrLookupFn = Callable[[str, int], Optional["MappedGithubPr"]]


@dataclass(frozen=True)
class MappedGithubIssue:
    github_repo: str
    github_issue_number: int


@dataclass(frozen=True)
class MappedGitcodeIssue:
    gitcode_repo: str
    gitcode_issue_number: int


@dataclass(frozen=True)
class MappedGitcodePr:
    gitcode_owner: str
    gitcode_repo: str
    gitcode_pr_number: int


@dataclass(frozen=True)
class MappedGithubPr:
    github_repo: str
    github_pr: int


def _gitcode_issue_markdown_link(mapped: MappedGitcodeIssue) -> str:
    n = int(mapped.gitcode_issue_number)
    repo = mapped.gitcode_repo.strip()
    return f"[#{n}](https://gitcode.com/{repo}/issues/{n})"


def _gitcode_pr_markdown_link(mapped: MappedGitcodePr) -> str:
    n = int(mapped.gitcode_pr_number)
    owner = mapped.gitcode_owner.strip()
    repo = mapped.gitcode_repo.strip()
    return f"[!{n}](https://gitcode.com/{owner}/{repo}/merge_requests/{n})"


def _github_pr_ref(mapped: MappedGithubPr, *, target_repo: str) -> str:
    gh_repo = (mapped.github_repo or "").strip()
    gh_num = int(mapped.github_pr)
    if not gh_repo or gh_num <= 0:
        return ""
    if gh_repo == target_repo:
        return f"#{gh_num}"
    return f"{gh_repo}#{gh_num}"


def compose_gitcode_pr_lookups(
    *lookups: Optional[GitcodePrLookupFn],
) -> Optional[GitcodePrLookupFn]:
    """Return first successful GitCode→GitHub PR lookup (Bot1, then Bot4, …)."""
    active = [fn for fn in lookups if fn is not None]
    if not active:
        return None

    def _lookup(gitcode_repo: str, number: int) -> Optional[MappedGithubPr]:
        for fn in active:
            mapped = fn(gitcode_repo, number)
            if mapped is not None:
                return mapped
        return None

    return _lookup


def compose_github_pr_lookups(
    *lookups: Optional[PrLookupFn],
) -> Optional[PrLookupFn]:
    """Return first successful GitHub→GitCode PR lookup (Bot1, then Bot4, …)."""
    active = [fn for fn in lookups if fn is not None]
    if not active:
        return None

    def _lookup(github_repo: str, number: int) -> Optional[MappedGitcodePr]:
        for fn in active:
            mapped = fn(github_repo, number)
            if mapped is not None:
                return mapped
        return None

    return _lookup


def rewrite_gitcode_issue_links(
    body: str,
    *,
    github_repo: str,
    lookup: Optional[GitcodeLookupFn],
    pr_lookup: Optional[GitcodePrLookupFn] = None,
) -> str:
    """Replace mapped GitCode issue/PR links with GitHub ``#N`` refs.

    Unmapped links (or missing lookup) are left unchanged.
    """
    if not body or (lookup is None and pr_lookup is None):
        return body

    target_repo = (github_repo or "").strip()

    def _replace_issue(match: re.Match[str]) -> str:
        if lookup is None:
            return match.group(0)
        owner = match.group(2)
        repo = match.group(3)
        number = int(match.group(4))
        gitcode_repo = f"{owner}/{repo}"
        mapped = lookup(gitcode_repo, number)
        if mapped is None:
            return match.group(0)
        gh_repo = (mapped.github_repo or "").strip()
        gh_num = int(mapped.github_issue_number)
        if not gh_repo or gh_num <= 0:
            return match.group(0)
        if gh_repo == target_repo:
            return f"#{gh_num}"
        return f"{gh_repo}#{gh_num}"

    def _replace_pr(match: re.Match[str]) -> str:
        if pr_lookup is None:
            return match.group(0)
        owner = match.group(2)
        repo = match.group(3)
        number = int(match.group(4))
        mapped = pr_lookup(f"{owner}/{repo}", number)
        if mapped is None:
            return match.group(0)
        ref = _github_pr_ref(mapped, target_repo=target_repo)
        return ref or match.group(0)

    def _replace_pr_url(match: re.Match[str]) -> str:
        if pr_lookup is None:
            return match.group(0)
        owner = match.group(1)
        repo = match.group(2)
        number = int(match.group(3))
        mapped = pr_lookup(f"{owner}/{repo}", number)
        if mapped is None:
            return match.group(0)
        ref = _github_pr_ref(mapped, target_repo=target_repo)
        return ref or match.group(0)

    text = _GITCODE_ISSUE_LINK_RE.sub(_replace_issue, body)
    text = _GITCODE_MR_BANG_MD_RE.sub(_replace_pr, text)
    text = _GITCODE_PR_HASH_MD_RE.sub(_replace_pr, text)
    text = _GITCODE_MR_URL_RE.sub(_replace_pr_url, text)
    text = _GITCODE_PULLS_URL_RE.sub(_replace_pr_url, text)
    return text


def _resolve_github_ref(
    repo: str,
    number: int,
    original: str,
    *,
    lookup: Optional[GithubLookupFn],
    pr_lookup: Optional[PrLookupFn],
) -> str:
    """Bot3 issue first, then Bot1/Bot4 PR; otherwise keep ``original``."""
    if lookup is not None:
        mapped = lookup(repo, number)
        if (
            mapped is not None
            and mapped.gitcode_repo
            and mapped.gitcode_issue_number > 0
        ):
            return _gitcode_issue_markdown_link(mapped)
    if pr_lookup is not None:
        pr = pr_lookup(repo, number)
        if (
            pr is not None
            and pr.gitcode_owner
            and pr.gitcode_repo
            and pr.gitcode_pr_number > 0
        ):
            return _gitcode_pr_markdown_link(pr)
    return original


def _rewrite_github_segment(
    segment: str,
    *,
    github_repo: str,
    lookup: Optional[GithubLookupFn],
    pr_lookup: Optional[PrLookupFn],
) -> str:
    """Rewrite GitHub issue/PR refs inside one unprotected text segment."""

    def _from_repo_num(repo: str, number: int, original: str) -> str:
        return _resolve_github_ref(
            repo, number, original, lookup=lookup, pr_lookup=pr_lookup
        )

    def _issue_md(match: re.Match[str]) -> str:
        return _from_repo_num(
            f"{match.group(2)}/{match.group(3)}", int(match.group(4)), match.group(0)
        )

    text = _GITHUB_ISSUE_MD_LINK_RE.sub(_issue_md, segment)

    def _pull_md(match: re.Match[str]) -> str:
        return _from_repo_num(
            f"{match.group(2)}/{match.group(3)}", int(match.group(4)), match.group(0)
        )

    text = _GITHUB_PULL_MD_LINK_RE.sub(_pull_md, text)

    def _issue_url(match: re.Match[str]) -> str:
        return _from_repo_num(
            f"{match.group(1)}/{match.group(2)}", int(match.group(3)), match.group(0)
        )

    text = _GITHUB_ISSUE_URL_RE.sub(_issue_url, text)

    def _pull_url(match: re.Match[str]) -> str:
        return _from_repo_num(
            f"{match.group(1)}/{match.group(2)}", int(match.group(3)), match.group(0)
        )

    text = _GITHUB_PULL_URL_RE.sub(_pull_url, text)

    def _qualified(match: re.Match[str]) -> str:
        return _from_repo_num(match.group(1), int(match.group(2)), match.group(0))

    text = _QUALIFIED_HASH_RE.sub(_qualified, text)

    default_repo = (github_repo or "").strip()

    def _bare(match: re.Match[str]) -> str:
        if not default_repo:
            return match.group(0)
        return _from_repo_num(default_repo, int(match.group(1)), match.group(0))

    return _BARE_HASH_RE.sub(_bare, text)


def _is_rewritable_github_md_link(piece: str) -> bool:
    return bool(
        _GITHUB_ISSUE_MD_LINK_RE.fullmatch(piece)
        or _GITHUB_PULL_MD_LINK_RE.fullmatch(piece)
    )


def _rewrite_github_outside_protected(
    segment: str,
    *,
    github_repo: str,
    lookup: Optional[GithubLookupFn],
    pr_lookup: Optional[PrLookupFn],
) -> str:
    link_parts: list[str] = []
    for index, piece in enumerate(_MARKDOWN_LINK_RE.split(segment)):
        if index % 2 == 1:
            if _is_rewritable_github_md_link(piece):
                link_parts.append(
                    _rewrite_github_segment(
                        piece,
                        github_repo=github_repo,
                        lookup=lookup,
                        pr_lookup=pr_lookup,
                    )
                )
            else:
                link_parts.append(piece)
            continue
        inline_parts: list[str] = []
        for inline_piece in _INLINE_CODE_RE.split(piece):
            if inline_piece.startswith("`") and inline_piece.endswith("`"):
                inline_parts.append(inline_piece)
            else:
                inline_parts.append(
                    _rewrite_github_segment(
                        inline_piece,
                        github_repo=github_repo,
                        lookup=lookup,
                        pr_lookup=pr_lookup,
                    )
                )
        link_parts.append("".join(inline_parts))
    return "".join(link_parts)


def rewrite_github_issue_refs(
    body: str,
    *,
    github_repo: str,
    lookup: Optional[GithubLookupFn] = None,
    pr_lookup: Optional[PrLookupFn] = None,
) -> str:
    """Replace mapped GitHub refs with GitCode issue/MR markdown links.

    Lookup order per ``#N``: Bot3 issue mapping, then Bot1 PR mapping.
    Unmapped refs are left unchanged. Skips fenced/inline code.
    """
    if not body or (lookup is None and pr_lookup is None):
        return body

    parts: list[str] = []
    for chunk in _FENCED_BLOCK_RE.split(body):
        if chunk.startswith("```") and chunk.endswith("```"):
            parts.append(chunk)
            continue
        parts.append(
            _rewrite_github_outside_protected(
                chunk,
                github_repo=github_repo,
                lookup=lookup,
                pr_lookup=pr_lookup,
            )
        )
    return "".join(parts)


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
    neutralized = neutralize_github_hash_autolinks((body or "").strip())
    pr_lookup = compose_gitcode_pr_lookups(
        None if pr_index is None else pr_index.lookup_by_gitcode,
        None if bot4_pr_index is None else bot4_pr_index.lookup,
        None if bot4_meta_resolver is None else bot4_meta_resolver.lookup,
    )
    rewritten = rewrite_gitcode_issue_links(
        neutralized,
        github_repo=github_repo,
        lookup=None if issue_index is None else issue_index.lookup,
        pr_lookup=pr_lookup,
    )
    lines = [META_START, f"head_sha: `{head_sha}`"]
    if stale:
        lines.append(
            "_Stale: GitHub PR head has moved on; "
            "preserving this CI result without changing `ci-running`._"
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
