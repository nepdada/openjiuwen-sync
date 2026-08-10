"""Rewrite cross-platform issue/PR refs using injected Bot3 / PR lookups."""

from __future__ import annotations

import re
from typing import Optional

from shared.cross_platform_links.models import (
    GitcodeLookupFn,
    GitcodePrLookupFn,
    GithubLookupFn,
    MappedGitcodeIssue,
    MappedGitcodePr,
    MappedGithubPr,
    PrLookupFn,
)
from shared.gitcode_comments.format import neutralize_github_hash_autolinks

# [#18](https://gitcode.com/openJiuwen/test-sync/issues/18)
# or [18](...) without ``#`` in the label (common GitCode UI paste)
_GITCODE_ISSUE_LINK_RE = re.compile(
    r"\[#?(\d+)\]\("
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
# Label may omit ``#`` (``[9](…/pulls/9)``).
_GITCODE_PR_HASH_MD_RE = re.compile(
    r"\[#?(\d+)\]\("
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

# Bare issue URL (not the target of a markdown link ``](url)``).
_GITCODE_ISSUE_URL_RE = re.compile(
    r"(?<!\]\()"
    r"https?://(?:www\.)?gitcode\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/issues/(\d+)/?",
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

# Bare issue URL (not the target of a markdown link ``](url)``).
_GITHUB_ISSUE_URL_RE = re.compile(
    r"(?<!\]\()"
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/issues/(\d+)/?",
    re.IGNORECASE,
)

# Bare pull URL (not the target of a markdown link ``](url)``).
_GITHUB_PULL_URL_RE = re.compile(
    r"(?<!\]\()"
    r"https?://(?:www\.)?github\.com/"
    r"([^/\s\)]+)/([^/\s\)]+)/pull/(\d+)/?",
    re.IGNORECASE,
)

_QUALIFIED_HASH_RE = re.compile(
    r"(?<![\w/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)(?!\d)"
)
# Skip ``[#N](...)`` labels so a rewritten cross-repo link is not re-mapped
# against the current repo via the display number.
_BARE_HASH_RE = re.compile(r"(?<![\[\w=/&])#(\d+)(?!\d)")

_FENCED_BLOCK_RE = re.compile(r"(```[\s\S]*?```)", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(`[^`\n]+`)")
_MARKDOWN_LINK_RE = re.compile(r"(\[[^\]]*\]\([^)]*\))")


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

    def _replace_issue_url(match: re.Match[str]) -> str:
        if lookup is None:
            return match.group(0)
        owner = match.group(1)
        repo = match.group(2)
        number = int(match.group(3))
        mapped = lookup(f"{owner}/{repo}", number)
        if mapped is None:
            return match.group(0)
        gh_repo = (mapped.github_repo or "").strip()
        gh_num = int(mapped.github_issue_number)
        if not gh_repo or gh_num <= 0:
            return match.group(0)
        if gh_repo == target_repo:
            return f"#{gh_num}"
        return f"{gh_repo}#{gh_num}"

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
    # Bare URLs after markdown so mapped ``[#N](url)`` is already collapsed.
    text = _GITCODE_ISSUE_URL_RE.sub(_replace_issue_url, text)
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

    def _pull_md(match: re.Match[str]) -> str:
        return _from_repo_num(
            f"{match.group(2)}/{match.group(3)}", int(match.group(4)), match.group(0)
        )

    # Whole-link segments: replace atomically so later URL/bare passes cannot
    # nest a current-repo mapping inside the rewritten (or original) link.
    if _GITHUB_ISSUE_MD_LINK_RE.fullmatch(segment) or _GITHUB_PULL_MD_LINK_RE.fullmatch(
        segment
    ):
        text = _GITHUB_ISSUE_MD_LINK_RE.sub(_issue_md, segment)
        return _GITHUB_PULL_MD_LINK_RE.sub(_pull_md, text)

    text = _GITHUB_ISSUE_MD_LINK_RE.sub(_issue_md, segment)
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

    Lookup order per ``#N``: Bot3 issue mapping, then Bot1/Bot4 PR mapping.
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


def prepare_gitcode_to_github_body(
    body: str,
    *,
    github_repo: str,
    lookup: Optional[GitcodeLookupFn] = None,
    pr_lookup: Optional[GitcodePrLookupFn] = None,
) -> str:
    """GitCode→GitHub body: neutralize bare ``#N``, then rewrite mapped links.

    Neutralize runs first so unmapped bare hashes do not autolink; rewrite runs
    after so mapped refs stay as real ``#N`` / ``owner/repo#N`` autolinks.
    """
    neutralized = neutralize_github_hash_autolinks((body or "").strip())
    return rewrite_gitcode_issue_links(
        neutralized,
        github_repo=github_repo,
        lookup=lookup,
        pr_lookup=pr_lookup,
    )


def prepare_github_to_gitcode_body(
    body: str,
    *,
    github_repo: str,
    lookup: Optional[GithubLookupFn] = None,
    pr_lookup: Optional[PrLookupFn] = None,
) -> str:
    """GitHub→GitCode body: rewrite mapped issue/PR refs to GitCode markdown links."""
    return rewrite_github_issue_refs(
        (body or "").strip(),
        github_repo=github_repo,
        lookup=lookup,
        pr_lookup=pr_lookup,
    )
