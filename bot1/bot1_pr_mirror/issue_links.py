"""Plan and format PR↔issue links for mirror MRs (GitHub ↔ GitCode)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Optional

from bot1_pr_mirror.models.state import IssueLinkTombstone, PendingIssueLink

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


@dataclass(frozen=True)
class SideLinkObservation:
    """Issue-link observations read from one platform side.

    ``managed_issues`` are **this platform's** issue numbers parsed from the
    Bot1 fenced Related Issues block (GitHub: ``Fixes #N``; GitCode: local
    issue markdown links). Opposite-platform numbers are never stored here.
    """

    native_github_issues: list[int] = field(default_factory=list)
    native_gitcode_issues: list[int] = field(default_factory=list)
    managed_issues: list[int] = field(default_factory=list)
    managed_block_hash: Optional[str] = None
    legacy_github_issues: list[int] = field(default_factory=list)
    legacy_gitcode_issues: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class IssueLinkReconcilePlan:
    """Pure next-state plan for symmetric issue-link materialization."""

    desired_pairs: list[tuple[int, int]]
    known_pairs: list[tuple[int, int]]
    tombstones: list[IssueLinkTombstone]
    pending: list[PendingIssueLink]
    clear_tombstone_keys: list[tuple[int, int]] = field(default_factory=list)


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


def plan_issue_link_reconcile(
    *,
    known_pairs: list[tuple[int, int]],
    tombstones: list[IssueLinkTombstone],
    github: SideLinkObservation,
    gitcode: SideLinkObservation,
    last_github_managed_hash: Optional[str],
    last_gitcode_managed_hash: Optional[str],
    lookup_from_github: Callable[[int], Optional[tuple[str, int]]],
    lookup_from_gitcode: Callable[[int], Optional[tuple[str, int]]],
    preferred_github_repo: str,
    preferred_gitcode_repo: str,
    now_iso: str,
    prev_github_native_issues: Optional[list[int]] = None,
    github_native_observation_ok: bool = True,
) -> IssueLinkReconcilePlan:
    """Plan desired pairs, delete intents, and unresolved one-sided links.

    Native and legacy observations always contribute to presence. Parsed
    managed-block **local** issue numbers only contribute to *presence*
    (unlink detection) when the observed managed-block hash does not match
    the last hash Bot1 itself wrote for that side — a matching hash means
    the block is an untouched echo of Bot1's own last write.

    Managed local issues always contribute to ``current_pairs`` (via Bot3
    lookup and/or ``known_pairs`` reconstruction), regardless of echo status,
    so tombstones can still subtract them.

    GitHub UI unlink often clears GraphQL ``closingIssuesReferences`` while
    leaving Bot1's managed ``Fixes #N`` in the PR body. When a successful
    GraphQL read shows an issue that was present last poll is gone now, that
    drop forces GitHub absence even if managed Fixes remain — so materialize
    can remove the fence line and sync GitCode.
    """
    github_managed_issues = set(_dedupe_positive_ints(github.managed_issues))
    gitcode_managed_issues = set(_dedupe_positive_ints(gitcode.managed_issues))

    gitcode_managed_is_echo = gitcode.managed_block_hash == last_gitcode_managed_hash

    github_native_legacy = set(
        _dedupe_positive_ints(
            [*github.native_github_issues, *github.legacy_github_issues]
        )
    )
    gitcode_native_legacy = set(
        _dedupe_positive_ints(
            [*gitcode.native_gitcode_issues, *gitcode.legacy_gitcode_issues]
        )
    )
    # GitHub: Bot1's managed ``Fixes #N`` lines ARE the platform association
    # (sidebar/closing refs come from body keywords). Always count them in
    # presence — echo exclusion here falsely tombstones removed_by=github and
    # deletes the GitCode fence on the next poll.
    #
    # GitCode: native UI associations are separate from the managed markdown
    # fence. When the fence hash matches Bot1's last write, exclude managed
    # from presence so a native UI unlink can still create a tombstone.
    github_presence = github_native_legacy | github_managed_issues
    gitcode_presence = gitcode_native_legacy | (
        set() if gitcode_managed_is_echo else gitcode_managed_issues
    )

    # GraphQL drop: previous poll had the issue in native GraphQL; this poll's
    # successful GraphQL read no longer lists it (UI unlink). Force absent.
    github_graphql_dropped: set[int] = set()
    if github_native_observation_ok and prev_github_native_issues is not None:
        prev_native = set(_dedupe_positive_ints(prev_github_native_issues))
        current_native = set(_dedupe_positive_ints(github.native_github_issues))
        github_graphql_dropped = prev_native - current_native

    current_pairs: set[tuple[int, int]] = set()
    pending: list[PendingIssueLink] = []

    def _pending(side: str, issue: int, reason: str) -> None:
        pending.append(
            PendingIssueLink(
                side=side,
                issue=issue,
                reason=reason,
                first_seen_at=now_iso,
                last_attempt_at=now_iso,
                attempts=1,
            )
        )

    def _map_github_issue(github_issue: int, *, allow_pending: bool) -> None:
        mapped = lookup_from_github(github_issue)
        if mapped is None:
            if allow_pending:
                _pending("github", github_issue, "bot3_mapping_not_found")
            return
        mapped_repo, gitcode_issue = mapped
        try:
            gitcode_issue = int(gitcode_issue)
        except (TypeError, ValueError):
            if allow_pending:
                _pending("github", github_issue, "bot3_mapping_not_found")
            return
        if (
            gitcode_issue <= 0
            or not str(mapped_repo or "").strip()
            or str(mapped_repo).strip() != preferred_gitcode_repo.strip()
        ):
            if allow_pending:
                reason = (
                    "cross_repo_unsupported"
                    if str(mapped_repo or "").strip()
                    else "bot3_mapping_not_found"
                )
                _pending("github", github_issue, reason)
            return
        current_pairs.add((github_issue, gitcode_issue))

    def _map_gitcode_issue(gitcode_issue: int, *, allow_pending: bool) -> None:
        mapped = lookup_from_gitcode(gitcode_issue)
        if mapped is None:
            if allow_pending:
                _pending("gitcode", gitcode_issue, "bot3_mapping_not_found")
            return
        mapped_repo, github_issue = mapped
        try:
            github_issue = int(github_issue)
        except (TypeError, ValueError):
            if allow_pending:
                _pending("gitcode", gitcode_issue, "bot3_mapping_not_found")
            return
        if (
            github_issue <= 0
            or not str(mapped_repo or "").strip()
            or str(mapped_repo).strip() != preferred_github_repo.strip()
        ):
            if allow_pending:
                reason = (
                    "cross_repo_unsupported"
                    if str(mapped_repo or "").strip()
                    else "bot3_mapping_not_found"
                )
                _pending("gitcode", gitcode_issue, reason)
            return
        current_pairs.add((github_issue, gitcode_issue))

    for github_issue in sorted(github_native_legacy | github_managed_issues):
        _map_github_issue(
            github_issue,
            allow_pending=github_issue in github_native_legacy,
        )

    for gitcode_issue in sorted(gitcode_native_legacy | gitcode_managed_issues):
        _map_gitcode_issue(
            gitcode_issue,
            allow_pending=gitcode_issue in gitcode_native_legacy,
        )

    # Reconstruct pairs from known state when managed block still lists a
    # local issue but Bot3 lookup is temporarily unavailable.
    for github_issue, gitcode_issue in _sort_issue_pairs(known_pairs):
        if (
            github_issue in github_managed_issues
            or gitcode_issue in gitcode_managed_issues
        ):
            current_pairs.add((github_issue, gitcode_issue))

    normalized_known = set(_sort_issue_pairs(known_pairs))
    active: dict[tuple[int, int], IssueLinkTombstone] = {}
    cleared: set[tuple[int, int]] = set()
    revoked: set[tuple[int, int]] = set()
    existing_tombstone_keys: set[tuple[int, int]] = set()

    def _github_present(issue: int) -> bool:
        if issue in github_graphql_dropped:
            return False
        return issue in github_presence

    for tombstone in tombstones:
        key = (int(tombstone.github_issue), int(tombstone.gitcode_issue))
        if key[0] <= 0 or key[1] <= 0 or tombstone.removed_by not in {
            "github",
            "gitcode",
        }:
            continue
        existing_tombstone_keys.add(key)
        github_present = _github_present(key[0])
        gitcode_present = key[1] in gitcode_presence
        removed_side_present = (
            github_present if tombstone.removed_by == "github" else gitcode_present
        )
        if not github_present and not gitcode_present:
            cleared.add(key)
            continue
        if removed_side_present:
            cleared.add(key)
            revoked.add(key)
            continue
        active[key] = tombstone

    for github_issue, gitcode_issue in sorted(normalized_known):
        key = (github_issue, gitcode_issue)
        github_present = _github_present(github_issue)
        gitcode_present = gitcode_issue in gitcode_presence
        if key in revoked:
            continue
        if not github_present and not gitcode_present:
            active.pop(key, None)
            if key in existing_tombstone_keys:
                cleared.add(key)
        elif not github_present:
            if key not in active or active[key].removed_by != "github":
                active[key] = IssueLinkTombstone(
                    github_issue=github_issue,
                    gitcode_issue=gitcode_issue,
                    removed_by="github",
                    removed_at=now_iso,
                )
        elif not gitcode_present:
            if key not in active or active[key].removed_by != "gitcode":
                active[key] = IssueLinkTombstone(
                    github_issue=github_issue,
                    gitcode_issue=gitcode_issue,
                    removed_by="gitcode",
                    removed_at=now_iso,
                )

    desired = sorted(current_pairs - set(active))
    next_tombstones = [active[key] for key in sorted(active)]
    return IssueLinkReconcilePlan(
        desired_pairs=desired,
        known_pairs=desired,
        tombstones=next_tombstones,
        pending=pending,
        clear_tombstone_keys=sorted(cleared),
    )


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


# ---------------------------------------------------------------------------
# Fenced Related Issues managed block (symmetric GitHub + GitCode bodies)
# ---------------------------------------------------------------------------

MANAGED_BLOCK_START = "<!-- bot1-related-issues -->"
MANAGED_BLOCK_END = "<!-- /bot1-related-issues -->"
MANAGED_BLOCK_HEADING = "Linked Closing Issues:"

_FENCED_BLOCK_RE = re.compile(
    re.escape(MANAGED_BLOCK_START) + r"[\s\S]*?" + re.escape(MANAGED_BLOCK_END),
    re.MULTILINE,
)

_RELATED_PAIR_LINE_RE = re.compile(
    r"^\s*-\s+GitHub\s+\[#(\d+)\]\(https://github\.com/[^/\s]+/[^/\s]+/issues/\1\)\s+"
    r"<\->\s+GitCode\s+\[#(\d+)\]\(https://gitcode\.com/[^/\s]+/[^/\s]+/issues/\2\)\s*$",
    re.MULTILINE | re.IGNORECASE,
)

_GITHUB_MANAGED_FIXES_LINE_RE = re.compile(
    r"(?im)^\s*-\s*Fixes\s+#(\d+)\s*$"
)

_GITCODE_MANAGED_LINK_LINE_RE = re.compile(
    r"(?im)^\s*-\s*\[#(\d+)\]\(https://gitcode\.com/[^/\s]+/[^/\s]+/issues/\1\)\s*$"
)


def github_issue_url(github_repo: str, issue_number: int) -> str:
    """Full GitHub issue URL for ``owner/repo`` slug."""
    return f"https://github.com/{github_repo.strip('/')}/issues/{int(issue_number)}"


def _sort_issue_pairs(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    normalized: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for github_n, gitcode_n in pairs:
        try:
            pair = (int(github_n), int(gitcode_n))
        except (TypeError, ValueError):
            continue
        if pair[0] <= 0 or pair[1] <= 0 or pair in seen:
            continue
        seen.add(pair)
        normalized.append(pair)
    normalized.sort(key=lambda item: (item[0], item[1]))
    return normalized


def _extract_fenced_block_text(body: Optional[str]) -> str:
    if not body:
        return ""
    match = _FENCED_BLOCK_RE.search(body)
    if match:
        return match.group(0)
    return ""


def render_related_issues_block(
    *,
    side: str,
    pairs: list[tuple[int, int]],
    github_repo: str = "",
    gitcode_owner: str = "",
    gitcode_repo: str = "",
) -> str:
    """Render a **platform-local** fenced Related Issues block.

    - ``side="github"``: only ``Fixes #N`` for GitHub issue numbers (sidebar /
      closingIssuesReferences). Never writes GitCode numbers.
    - ``side="gitcode"``: only local GitCode markdown issue links. Never writes
      GitHub numbers or Fixes/Closes/Resolves.
    """
    sorted_pairs = _sort_issue_pairs(pairs)
    lines = [MANAGED_BLOCK_START, MANAGED_BLOCK_HEADING]
    side_key = (side or "").strip().lower()
    if side_key == "github":
        numbers = _dedupe_positive_ints(github_n for github_n, _ in sorted_pairs)
        numbers.sort()
        for github_n in numbers:
            lines.append(f"- Fixes #{github_n}")
    elif side_key == "gitcode":
        numbers = _dedupe_positive_ints(gitcode_n for _, gitcode_n in sorted_pairs)
        numbers.sort()
        for gitcode_n in numbers:
            url = gitcode_issue_url(gitcode_owner, gitcode_repo, gitcode_n)
            lines.append(f"- [#{gitcode_n}]({url})")
    else:
        raise ValueError(f"unsupported related-issues side: {side!r}")
    lines.append(MANAGED_BLOCK_END)
    return "\n".join(lines)


def parse_github_related_issue_numbers(body: Optional[str]) -> list[int]:
    """Local GitHub issue numbers from the Bot1 fenced block (Fixes lines).

    Also reads legacy dual-platform pair lines (github side only) for upgrade.
    """
    text = _extract_fenced_block_text(body)
    if not text:
        return []
    numbers: list[int] = []
    seen: set[int] = set()
    for match in _GITHUB_MANAGED_FIXES_LINE_RE.finditer(text):
        n = int(match.group(1))
        if n in seen:
            continue
        seen.add(n)
        numbers.append(n)
    for github_n, _gitcode_n in _RELATED_PAIR_LINE_RE.findall(text):
        n = int(github_n)
        if n in seen:
            continue
        seen.add(n)
        numbers.append(n)
    return numbers


def parse_gitcode_related_issue_numbers(body: Optional[str]) -> list[int]:
    """Local GitCode issue numbers from the Bot1 fenced block.

    Also reads legacy dual-platform pair lines (gitcode side only) for upgrade.
    """
    text = _extract_fenced_block_text(body)
    if not text:
        return []
    numbers: list[int] = []
    seen: set[int] = set()
    for match in _GITCODE_MANAGED_LINK_LINE_RE.finditer(text):
        n = int(match.group(1))
        if n in seen:
            continue
        seen.add(n)
        numbers.append(n)
    for _github_n, gitcode_n in _RELATED_PAIR_LINE_RE.findall(text):
        n = int(gitcode_n)
        if n in seen:
            continue
        seen.add(n)
        numbers.append(n)
    return numbers


def parse_related_issues_block(body: Optional[str]) -> list[tuple[int, int]]:
    """Legacy helper: extract dual-platform pairs if present in an old fence.

    New platform-local blocks do not encode pairs; prefer
    :func:`parse_github_related_issue_numbers` /
    :func:`parse_gitcode_related_issue_numbers`.
    """
    if not body:
        return []
    text = _extract_fenced_block_text(body) or body
    pairs: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for github_n, gitcode_n in _RELATED_PAIR_LINE_RE.findall(text):
        pair = (int(github_n), int(gitcode_n))
        if pair in seen:
            continue
        seen.add(pair)
        pairs.append(pair)
    pairs.sort(key=lambda item: (item[0], item[1]))
    return pairs


def _normalize_related_issues_block_content(block: str) -> str:
    text = block or ""
    match = _FENCED_BLOCK_RE.search(text)
    if match:
        text = match.group(0)
    elif MANAGED_BLOCK_START in text or MANAGED_BLOCK_END in text:
        start = text.find(MANAGED_BLOCK_START)
        end = text.find(MANAGED_BLOCK_END)
        if start != -1 and end != -1 and end > start:
            text = text[start : end + len(MANAGED_BLOCK_END)]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def related_issues_block_hash(block_inner_or_full_fence: str) -> str:
    """Stable sha256 hex digest of normalized fenced block content."""
    normalized = _normalize_related_issues_block_content(block_inner_or_full_fence)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def upsert_related_issues_block(body: str, block: str) -> str:
    """Replace an existing fenced block or append ``block``; never edit outside."""
    text = body or ""
    fence = block
    match = _FENCED_BLOCK_RE.search(text)
    if match:
        return text[: match.start()] + fence + text[match.end() :]
    if text:
        if text.endswith("\n\n"):
            separator = ""
        elif text.endswith("\n"):
            separator = "\n"
        else:
            separator = "\n\n"
        trailing = "" if fence.endswith("\n") else "\n"
        return text + separator + fence + trailing
    trailing = "" if fence.endswith("\n") else "\n"
    return fence + trailing


def list_legacy_bot1_github_issue_numbers(body: Optional[str]) -> list[int]:
    """Legacy GitHub-side Bot1 issue numbers from labeled closing lines."""
    return list_managed_github_closing_issue_numbers(body)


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


def remove_legacy_bot1_issue_link_lines(
    body: str,
    *,
    gitcode_owner: str = "",
    gitcode_repo: str = "",
) -> str:
    """Remove legacy Bot1 labeled issue-link lines; preserve author bare ``Fixes #N``."""
    text = body or ""
    if not text:
        return text

    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        drop = False
        if re.fullmatch(r"(?i)Related issue:\s*Fixes\s+#\d+", stripped):
            drop = True
        elif gitcode_owner and gitcode_repo:
            labeled = re.fullmatch(
                rf"(?i)Related issue:\s*\[#(\d+)\]\(https://gitcode\.com/{re.escape(gitcode_owner)}/{re.escape(gitcode_repo)}/issues/\1\)",
                stripped,
            )
            drop = bool(labeled)
        elif re.fullmatch(
            r"(?i)Related issue:\s*\[#\d+\]\(https://gitcode\.com/[^/\s]+/[^/\s]+/issues/\d+\)",
            stripped,
        ):
            drop = True
        if not drop:
            kept.append(line)

    return "".join(kept)


def list_legacy_bot1_gitcode_issue_numbers(
    body: Optional[str],
    *,
    owner: str,
    repo: str,
) -> list[int]:
    """Legacy GitCode-side Bot1 issue numbers from ``Related issue:`` labeled lines only."""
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
    for match in re.finditer(
        rf"(?im)^Related issue:\s*\[#(\d+)\]\(https://gitcode\.com/{re.escape(owner)}/{re.escape(repo)}/issues/\1\)\s*$",
        body,
    ):
        n = int(match.group(1))
        if n not in seen:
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
