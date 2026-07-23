"""Plan and format PR↔issue links for mirror MRs (GitHub ↔ GitCode)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Optional

# GitHub closing keywords (case-insensitive) followed by #N.
_CLOSING_ISSUE_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b"
)

# GitCode associates MRs when the description contains a full issue URL
# (markdown link or bare URL), not GitHub-style ``Fixes #N``.
_GITCODE_ISSUE_URL_RE = re.compile(
    r"https://gitcode\.com/[^/\s]+/[^/\s]+/issues/(\d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IssueLinkPlan:
    """Mapped GitCode issues plus GitHub issues still waiting on Bot3."""

    mapped: list[tuple[int, int]]  # (github_issue, gitcode_issue)
    pending_github: list[int]
    # Reverse-sync echoes (Bot1-written GitHub closing lines) skipped for loop prevention.
    ignored_github: list[int] = field(default_factory=list)

    @property
    def gitcode_issue_numbers(self) -> list[int]:
        return [gitcode_n for _, gitcode_n in self.mapped]


@dataclass(frozen=True)
class ReverseIssueLinkPlan:
    """GitCode→GitHub plan: mapped pairs, pending GitCode issues, ignored echoes.

    ``ignored_gitcode`` are associations skipped for loop prevention (typically
    Bot1 forward-sync writes that should not be mirrored back to GitHub).
    """

    mapped: list[tuple[int, int]]  # (github_issue, gitcode_issue)
    pending_gitcode: list[int]
    ignored_gitcode: list[int]

    @property
    def github_issue_numbers(self) -> list[int]:
        return [github_n for github_n, _ in self.mapped]


@dataclass(frozen=True)
class GitCodeIssueLinkSet:
    """Current GitCode MR↔issue associations from API and bot-managed body lines.

    Forward sync writes ``Related issue: [#N](...)`` into the MR body (GitCode
    associates via issue URLs). Humans / the GitCode UI may also link issues
    through the native ``pulls/.../issues`` API. Reverse sync needs both, but
    must keep sources distinct so Bot1-written body links can be ignored later
    when preventing echo loops.
    """

    api_numbers: list[int]
    body_managed_numbers: list[int]

    @property
    def all_numbers(self) -> list[int]:
        """Union used as the effective GitCode-side association set."""
        return _dedupe_positive_ints(
            list(self.api_numbers) + list(self.body_managed_numbers)
        )

    @property
    def api_only_numbers(self) -> list[int]:
        body = set(self.body_managed_numbers)
        return [n for n in self.api_numbers if n not in body]

    @property
    def body_only_numbers(self) -> list[int]:
        api = set(self.api_numbers)
        return [n for n in self.body_managed_numbers if n not in api]


def _dedupe_positive_ints(values: Iterable[object]) -> list[int]:
    numbers: list[int] = []
    seen: set[int] = set()
    for raw in values:
        try:
            number = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number <= 0 or number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    return numbers


def build_gitcode_issue_link_set(
    *,
    api_numbers: Iterable[object] = (),
    body_managed_numbers: Iterable[object] = (),
) -> GitCodeIssueLinkSet:
    """Normalize API + body sources into a :class:`GitCodeIssueLinkSet`."""
    return GitCodeIssueLinkSet(
        api_numbers=_dedupe_positive_ints(api_numbers),
        body_managed_numbers=_dedupe_positive_ints(body_managed_numbers),
    )


def parse_closing_issue_numbers_from_body(body: Optional[str]) -> list[int]:
    """Extract closing-keyword issue numbers from a PR body (order preserved, deduped)."""
    if not body:
        return []
    seen: set[int] = set()
    numbers: list[int] = []
    for match in _CLOSING_ISSUE_RE.finditer(body):
        number = int(match.group(1))
        if number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    return numbers


# ---------------------------------------------------------------------------
# GitHub write path for PR↔issue links
#
# GitHub has no REST/GraphQL mutation to set Development / closingIssuesReferences.
# Official write mechanism: put closing keywords (Fixes/Closes/Resolves #N) in the
# PR body, then PATCH /repos/{owner}/{repo}/pulls/{number}. Sidebar "manual"
# links are UI-only and cannot be created or removed via API.
#
# Bot1 writes a labeled line so reverse sync can add/remove without touching
# human-authored bare ``Fixes #N`` prose:
#   Related issue: Fixes #N
# ---------------------------------------------------------------------------


def github_closing_issue_link(issue_number: int) -> str:
    """Bot-managed GitHub body line that creates a closing-issue reference."""
    return f"Related issue: Fixes #{int(issue_number)}"


def body_has_github_closing_issue_reference(
    body: Optional[str],
    issue_number: int,
) -> bool:
    """True if body already links ``issue_number`` via any closing keyword."""
    if not body:
        return False
    n = int(issue_number)
    if github_closing_issue_link(n) in body:
        return True
    return bool(re.search(rf"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#{n}\b", body))


def append_github_closing_issue_links(body: str, issue_numbers: list[int]) -> str:
    """Append bot-managed ``Related issue: Fixes #N`` lines when missing."""
    text = body or ""
    to_add = [
        n
        for n in _dedupe_positive_ints(issue_numbers)
        if not body_has_github_closing_issue_reference(text, n)
    ]
    if not to_add:
        return text
    block = "\n".join(github_closing_issue_link(n) for n in to_add)
    if text.strip():
        return text.rstrip() + "\n\n" + block + "\n"
    return block + "\n"


def remove_github_closing_issue_links(body: str, issue_numbers: list[int]) -> str:
    """Remove bot-managed closing-issue lines for the given numbers only."""
    text = body or ""
    numbers = set(_dedupe_positive_ints(issue_numbers))
    if not text or not numbers:
        return text

    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        drop = False
        for n in numbers:
            if stripped == github_closing_issue_link(n):
                drop = True
                break
        if not drop:
            kept.append(line)

    updated = "".join(kept)
    updated = re.sub(r"\n{3,}", "\n\n", updated)
    return updated.rstrip() + ("\n" if updated.strip() else "")


def list_managed_github_closing_issue_numbers(body: Optional[str]) -> list[int]:
    """Issue numbers from bot-managed ``Related issue: Fixes #N`` lines."""
    if not body:
        return []
    found: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(
        r"(?im)^Related issue:\s*Fixes\s+#(\d+)\s*$",
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    return found


def gitcode_issue_url(owner: str, repo: str, issue_number: int) -> str:
    return f"https://gitcode.com/{owner}/{repo}/issues/{int(issue_number)}"


def gitcode_issue_markdown_link(owner: str, repo: str, issue_number: int) -> str:
    n = int(issue_number)
    return f"Related issue: [#{n}]({gitcode_issue_url(owner, repo, n)})"


def body_has_gitcode_issue_reference(
    body: Optional[str],
    issue_number: int,
    *,
    owner: str = "",
    repo: str = "",
) -> bool:
    if not body:
        return False
    n = int(issue_number)
    if owner and repo:
        url = gitcode_issue_url(owner, repo, n)
        if url.lower() in body.lower():
            return True
        md = gitcode_issue_markdown_link(owner, repo, n)
        if md in body:
            return True
    # Any gitcode issue URL ending with this number (legacy / other repos).
    for match in _GITCODE_ISSUE_URL_RE.finditer(body):
        if int(match.group(1)) == n:
            return True
    # Legacy bot1 ``Fixes #N`` lines — treat as already present to avoid dup noise.
    if re.search(rf"(?i)\bFixes\s+#{n}\b", body):
        return True
    return False


def append_gitcode_issue_links(
    body: str,
    issue_numbers: list[int],
    *,
    owner: str,
    repo: str,
) -> str:
    """Append GitCode markdown issue links for numbers not already referenced."""
    text = body or ""
    to_add = [
        n
        for n in issue_numbers
        if n and not body_has_gitcode_issue_reference(text, n, owner=owner, repo=repo)
    ]
    unique: list[int] = []
    seen: set[int] = set()
    for number in to_add:
        if number in seen:
            continue
        seen.add(number)
        unique.append(number)
    if not unique:
        return text
    block = "\n".join(gitcode_issue_markdown_link(owner, repo, n) for n in unique)
    if text.strip():
        return text.rstrip() + "\n\n" + block + "\n"
    return block + "\n"


def remove_gitcode_issue_links(
    body: str,
    issue_numbers: list[int],
    *,
    owner: str,
    repo: str,
) -> str:
    """Remove bot-managed issue link lines for the given numbers."""
    text = body or ""
    if not text or not issue_numbers:
        return text
    numbers = sorted({int(n) for n in issue_numbers if n})
    if not numbers:
        return text

    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        drop = False
        for n in numbers:
            url = gitcode_issue_url(owner, repo, n)
            labeled = gitcode_issue_markdown_link(owner, repo, n)
            bare = f"[#{n}]({url})"
            if stripped == labeled or stripped == bare or stripped == url:
                drop = True
                break
            if re.fullmatch(rf"(?i)Fixes\s+#{n}", stripped):
                drop = True
                break
        if not drop:
            kept.append(line)

    updated = "".join(kept)
    # Collapse runs of blank lines left by removals.
    updated = re.sub(r"\n{3,}", "\n\n", updated)
    return updated.rstrip() + ("\n" if updated.strip() else "")


def list_managed_gitcode_issue_numbers(
    body: Optional[str],
    *,
    owner: str,
    repo: str,
) -> list[int]:
    """Issue numbers referenced by bot-managed link lines in ``body``."""
    if not body:
        return []
    found: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(
        rf"(?im)^(?:Related issue:\s*)?\[#(\d+)\]\(https://gitcode\.com/{re.escape(owner)}/{re.escape(repo)}/issues/\1\)\s*$"
        ,
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    for match in re.finditer(r"(?im)^Fixes\s+#(\d+)\s*$", body):
        n = int(match.group(1))
        if n not in seen:
            seen.add(n)
            found.append(n)
    for match in _GITCODE_ISSUE_URL_RE.finditer(body):
        n = int(match.group(1))
        url = match.group(0)
        expected_prefix = f"https://gitcode.com/{owner}/{repo}/issues/".lower()
        if url.lower().startswith(expected_prefix) and n not in seen:
            seen.add(n)
            found.append(n)
    return found


def resolve_desired_issue_pairs(
    *,
    plan: IssueLinkPlan,
    previous_pairs: list[tuple[int, int]],
    github_closing: list[int],
) -> tuple[list[tuple[int, int]], list[int]]:
    """Compute (github, gitcode) pairs to keep after a GitHub closing-issues refresh.

    Drops pairs whose GitHub issue is no longer closing/related. Keeps previous
    pairs while the GitHub issue is still present but Bot3 mapping is pending.
    """
    closing = set()
    for raw in github_closing:
        try:
            closing.add(int(raw))
        except (TypeError, ValueError):
            continue
    pending = set(plan.pending_github)
    pairs: list[tuple[int, int]] = []
    seen_github: set[int] = set()
    seen_gitcode: set[int] = set()

    def _add(github_n: int, gitcode_n: int) -> None:
        if github_n in seen_github or gitcode_n in seen_gitcode:
            return
        seen_github.add(github_n)
        seen_gitcode.add(gitcode_n)
        pairs.append((github_n, gitcode_n))

    for github_n, gitcode_n in plan.mapped:
        _add(github_n, gitcode_n)

    for github_n, gitcode_n in previous_pairs:
        try:
            gh = int(github_n)
            gc = int(gitcode_n)
        except (TypeError, ValueError):
            continue
        if gh <= 0:
            # Legacy unknown github side: keep only while still desired via plan
            # or while any closing issue is pending mapping.
            if gc in seen_gitcode:
                continue
            if gc in set(plan.gitcode_issue_numbers):
                continue
            if pending and gc not in seen_gitcode:
                # Conservative: avoid dropping while mapping is incomplete.
                seen_gitcode.add(gc)
                pairs.append((0, gc))
            continue
        if gh not in closing:
            continue
        if gh in pending:
            _add(gh, gc)

    return pairs, [gc for _, gc in pairs if gc > 0]


# Backwards-compatible aliases (tests / older call sites).
def body_has_fixes_reference(body: Optional[str], issue_number: int) -> bool:
    return body_has_gitcode_issue_reference(body, issue_number)


def append_fixes_references(body: str, issue_numbers: list[int]) -> str:
    """Deprecated: prefer :func:`append_gitcode_issue_links` with owner/repo."""
    return append_gitcode_issue_links(body, issue_numbers, owner="unknown", repo="unknown")


def plan_issue_links(
    *,
    github_issue_numbers: list[int],
    lookup: Callable[[int], Optional[tuple[str, int]]],
    preferred_gitcode_repo: str = "",
    ignore_github_numbers: Iterable[object] = (),
) -> IssueLinkPlan:
    """Map GitHub issue numbers via ``lookup``; prefer preferred_gitcode_repo when set.

    ``ignore_github_numbers`` skips Bot1 reverse-sync echoes so they are not
    treated as human GitHub associations and rewritten onto GitCode.
    """
    ignore = set(_dedupe_positive_ints(ignore_github_numbers))
    mapped: list[tuple[int, int]] = []
    pending: list[int] = []
    ignored: list[int] = []
    seen_github: set[int] = set()
    seen_gitcode: set[int] = set()
    preferred = (preferred_gitcode_repo or "").strip()

    for github_n in github_issue_numbers:
        try:
            number = int(github_n)
        except (TypeError, ValueError):
            continue
        if number in seen_github:
            continue
        seen_github.add(number)
        if number in ignore:
            ignored.append(number)
            continue
        result = lookup(number)
        if result is None:
            pending.append(number)
            continue
        gitcode_repo, gitcode_n = result
        if preferred and gitcode_repo and gitcode_repo != preferred:
            pending.append(number)
            continue
        if gitcode_n in seen_gitcode:
            continue
        seen_gitcode.add(gitcode_n)
        mapped.append((number, gitcode_n))

    return IssueLinkPlan(
        mapped=mapped,
        pending_github=pending,
        ignored_github=ignored,
    )


def plan_reverse_issue_links(
    *,
    link_set: GitCodeIssueLinkSet,
    lookup: Callable[[int], Optional[tuple[str, int]]],
    preferred_github_repo: str = "",
    ignore_gitcode_numbers: Iterable[object] = (),
) -> ReverseIssueLinkPlan:
    """Map GitCode associations to GitHub issues (reverse of :func:`plan_issue_links`).

    ``lookup(gitcode_issue)`` returns ``(github_repo, github_issue)`` or ``None``.
    Numbers in ``ignore_gitcode_numbers`` are treated as Bot1 forward-sync echoes
    and skipped (loop-prevention skeleton); remaining unmapped numbers go to
    ``pending_gitcode`` for later retry when Bot3 mapping is ready.
    """
    ignore = set(_dedupe_positive_ints(ignore_gitcode_numbers))
    preferred = (preferred_github_repo or "").strip()

    ignored: list[int] = []
    candidates: list[int] = []
    for gitcode_n in link_set.all_numbers:
        if gitcode_n in ignore:
            ignored.append(gitcode_n)
            continue
        candidates.append(gitcode_n)

    mapped: list[tuple[int, int]] = []
    pending: list[int] = []
    seen_github: set[int] = set()
    seen_gitcode: set[int] = set()

    for gitcode_n in candidates:
        if gitcode_n in seen_gitcode:
            continue
        seen_gitcode.add(gitcode_n)
        result = lookup(gitcode_n)
        if result is None:
            pending.append(gitcode_n)
            continue
        github_repo, github_n = result
        try:
            github_n = int(github_n)
        except (TypeError, ValueError):
            pending.append(gitcode_n)
            continue
        if github_n <= 0:
            pending.append(gitcode_n)
            continue
        if preferred and github_repo and str(github_repo).strip() != preferred:
            pending.append(gitcode_n)
            continue
        if github_n in seen_github:
            continue
        seen_github.add(github_n)
        mapped.append((github_n, gitcode_n))

    return ReverseIssueLinkPlan(
        mapped=mapped,
        pending_gitcode=pending,
        ignored_gitcode=ignored,
    )


def resolve_desired_reverse_issue_pairs(
    *,
    plan: ReverseIssueLinkPlan,
    previous_pairs: list[tuple[int, int]],
    gitcode_linked: list[int],
) -> tuple[list[tuple[int, int]], list[int]]:
    """Compute (github, gitcode) pairs to keep after a GitCode link refresh.

    Drops pairs whose GitCode issue is no longer linked. Keeps previous pairs
    while the GitCode issue is still present but Bot3 mapping is pending.
    Returns ``(pairs, desired_github_issue_numbers)``.
    """
    linked = set(_dedupe_positive_ints(gitcode_linked))
    pending = set(plan.pending_gitcode)
    pairs: list[tuple[int, int]] = []
    seen_github: set[int] = set()
    seen_gitcode: set[int] = set()

    def _add(github_n: int, gitcode_n: int) -> None:
        if github_n in seen_github or gitcode_n in seen_gitcode:
            return
        if github_n <= 0 or gitcode_n <= 0:
            return
        seen_github.add(github_n)
        seen_gitcode.add(gitcode_n)
        pairs.append((github_n, gitcode_n))

    for github_n, gitcode_n in plan.mapped:
        _add(github_n, gitcode_n)

    for github_n, gitcode_n in previous_pairs:
        try:
            gh = int(github_n)
            gc = int(gitcode_n)
        except (TypeError, ValueError):
            continue
        if gc not in linked:
            continue
        if gc in pending:
            _add(gh, gc)

    return pairs, [gh for gh, _ in pairs]
