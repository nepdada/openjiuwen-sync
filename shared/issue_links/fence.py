"""Fenced Related Issues managed block (symmetric GitHub + GitCode bodies)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class FenceMarkers:
    start: str
    end: str


NEUTRAL_FENCE_MARKERS = FenceMarkers(
    "<!-- related-issues -->", "<!-- /related-issues -->"
)
LEGACY_BOT1_FENCE_MARKERS = FenceMarkers(
    "<!-- bot1-related-issues -->", "<!-- /bot1-related-issues -->"
)
ALL_FENCE_MARKERS: tuple[FenceMarkers, ...] = (
    NEUTRAL_FENCE_MARKERS,
    LEGACY_BOT1_FENCE_MARKERS,
)

MANAGED_BLOCK_HEADING = "Linked Closing Issues:"

_FENCED_BLOCK_RE = re.compile(
    "|".join(
        re.escape(markers.start) + r"[\s\S]*?" + re.escape(markers.end)
        for markers in ALL_FENCE_MARKERS
    ),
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


def gitcode_issue_url(owner: str, repo: str, issue_number: int) -> str:
    return f"https://gitcode.com/{owner}/{repo}/issues/{int(issue_number)}"


def github_issue_url(github_repo: str, issue_number: int) -> str:
    """Full GitHub issue URL for ``owner/repo`` slug."""
    return f"https://github.com/{github_repo.strip('/')}/issues/{int(issue_number)}"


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
    markers: FenceMarkers = NEUTRAL_FENCE_MARKERS,
) -> str:
    """Render a **platform-local** fenced Related Issues block.

    - ``side="github"``: only ``Fixes #N`` for GitHub issue numbers (sidebar /
      closingIssuesReferences). Never writes GitCode numbers.
    - ``side="gitcode"``: only local GitCode markdown issue links. Never writes
      GitHub numbers or Fixes/Closes/Resolves.
    """
    sorted_pairs = _sort_issue_pairs(pairs)
    lines = [markers.start, MANAGED_BLOCK_HEADING]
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
    lines.append(markers.end)
    return "\n".join(lines)


def parse_github_related_issue_numbers(body: Optional[str]) -> list[int]:
    """Local GitHub issue numbers from the fenced block (Fixes lines).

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
    """Local GitCode issue numbers from the fenced block.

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


def _normalize_related_issues_block_content(block: str) -> str:
    text = block or ""
    match = _FENCED_BLOCK_RE.search(text)
    if match:
        text = match.group(0)
    else:
        for markers in ALL_FENCE_MARKERS:
            if markers.start in text or markers.end in text:
                start = text.find(markers.start)
                end = text.find(markers.end)
                if start != -1 and end != -1 and end > start:
                    text = text[start : end + len(markers.end)]
                    break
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
    """Replace all existing fenced blocks or append ``block``; never edit outside."""
    text = body or ""
    fence = block
    matches = list(_FENCED_BLOCK_RE.finditer(text))
    if matches:
        parts: list[str] = []
        last_end = 0
        inserted = False
        for match in matches:
            parts.append(text[last_end : match.start()])
            if not inserted:
                parts.append(fence)
                inserted = True
            last_end = match.end()
        parts.append(text[last_end:])
        return "".join(parts)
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


def body_has_managed_related_issues_fence(body: str) -> bool:
    """Return True when ``body`` contains a known managed fence block."""
    return bool(_extract_fenced_block_text(body))


def strip_related_issues_block(body: Optional[str]) -> str:
    """Remove managed related-issues fences; leave human-visible body text."""
    text = body or ""
    cleaned = _FENCED_BLOCK_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def extract_related_issues_block(body: Optional[str]) -> str:
    """Return the first managed related-issues fence, or empty string."""
    return _extract_fenced_block_text(body)


def preserve_related_issues_block(new_body: str, previous_body: Optional[str]) -> str:
    """Keep the managed fence from ``previous_body`` on top of ``new_body``.

    Body sync should not carry or invent related-issues fences; issue-link
    pollers own those. When replacing a PR body, reattach any fence that was
    already on the target so a title/body sync does not wipe it.
    """
    cleaned = strip_related_issues_block(new_body)
    fence = extract_related_issues_block(previous_body)
    if not fence:
        return cleaned
    return upsert_related_issues_block(cleaned, fence).strip()
