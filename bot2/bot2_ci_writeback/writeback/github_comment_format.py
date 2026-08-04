"""Format GitHub → GitCode reverse-sync comment bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional, Sequence

from bot2_ci_writeback.sync.issue_links import (
    compose_github_pr_lookups,
    rewrite_github_issue_refs,
)
from shared.gitcode_comments.rules import (
    is_bare_ci_pipeline_comment,
    is_command_only_comment,
)

if TYPE_CHECKING:
    from bot2_ci_writeback.sync.issue_links import (
        Bot1PrIndex,
        Bot3IssueIndex,
        Bot4MetaPrResolver,
        Bot4PrIndex,
    )

REVERSE_META_START = "<!-- bot2-github-comment-sync -->"

_DEFAULT_SUMMARY_MAX = 80


def truncate_summary(text: str, *, max_len: int = _DEFAULT_SUMMARY_MAX) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= max_len:
        return compact
    if max_len <= 1:
        return compact[:max_len]
    return compact[: max_len - 1] + "…"


def format_github_to_gitcode_comment(
    *,
    author: str,
    body: str,
    reply_to_author: str = "",
    reply_to_summary: str = "",
    path: str = "",
    line: int = 0,
    github_repo: str = "",
    issue_index: Optional["Bot3IssueIndex"] = None,
    pr_index: Optional["Bot1PrIndex"] = None,
    bot4_pr_index: Optional["Bot4PrIndex"] = None,
    bot4_meta_resolver: Optional["Bot4MetaPrResolver"] = None,
) -> str:
    """Build a GitCode comment body for a mirrored GitHub comment.

    Visible text comes first; the HTML marker is last so UIs that hide HTML
    comments still show the author line and body.

    Command-only bodies (``/lgtm``, ``ci-pipeline``, ``ci-pipeline-enterprise``, …)
    are posted **bare** — no attribution line, no reverse marker, and no trailing
    newline — so GitCode-side bots can parse them with exact string match. Forward
    denylist blocks those same bodies from syncing back to GitHub.

    Mapped GitHub ``#N`` refs become GitCode links (Bot3 issue first, then
    Bot1/Bot4 PR→MR, then bot4-pr-sync-meta on the PR body); unmapped refs stay
    unchanged.
    """
    if is_command_only_comment(body):
        # Exact single-line tokens (esp. ci-pipeline / ci-pipeline-enterprise):
        # GitCode bots reject trailing/leading newlines.
        lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
        if len(lines) == 1 and is_bare_ci_pipeline_comment(lines[0]):
            return lines[0]
        return "\n".join(lines)

    login = (author or "").strip() or "unknown"
    text = rewrite_github_issue_refs(
        (body or "").rstrip(),
        github_repo=github_repo,
        lookup=None if issue_index is None else issue_index.lookup_by_github,
        pr_lookup=compose_github_pr_lookups(
            None if pr_index is None else pr_index.lookup,
            None if bot4_pr_index is None else bot4_pr_index.lookup_by_github,
            None if bot4_meta_resolver is None else bot4_meta_resolver.lookup_by_github,
        ),
    )
    # Avoid "[label]: …" — Markdown treats that as a reference-link definition
    # and can hide the following line as a URL target.
    lines = [
        f"@{login} on GitHub:",
        "",
        text,
    ]
    if path:
        loc = f"{path}:{line}" if line > 0 else path
        lines.append("")
        lines.append(f"_Location: `{loc}`_")
    if reply_to_author or reply_to_summary:
        who = (reply_to_author or "").strip() or "unknown"
        summary = truncate_summary(reply_to_summary)
        lines.append("")
        lines.append(f"> 回复 @{who} / 原评论摘要：{summary}")
    lines.append("")
    lines.append(REVERSE_META_START)
    return "\n".join(lines).rstrip() + "\n"


def format_github_review_submission(
    *,
    author: str,
    state: str,
    body: str = "",
    locations: Sequence[tuple[str, int]] = (),
    github_repo: str = "",
    issue_index: Optional["Bot3IssueIndex"] = None,
    pr_index: Optional["Bot1PrIndex"] = None,
    bot4_pr_index: Optional["Bot4PrIndex"] = None,
    bot4_meta_resolver: Optional["Bot4MetaPrResolver"] = None,
) -> str:
    """Build a GitCode conversation note for a GitHub review submission.

    Includes review state, optional summary body, and ``path:line`` locations for
    comments bundled in that review (even when the review body is empty).
    """
    login = (author or "").strip() or "unknown"
    state_text = (state or "").strip().upper() or "COMMENTED"
    lines = [
        f"@{login} submitted a GitHub review:",
        f"**State:** `{state_text}`",
    ]
    text = rewrite_github_issue_refs(
        (body or "").rstrip(),
        github_repo=github_repo,
        lookup=None if issue_index is None else issue_index.lookup_by_github,
        pr_lookup=compose_github_pr_lookups(
            None if pr_index is None else pr_index.lookup,
            None if bot4_pr_index is None else bot4_pr_index.lookup_by_github,
            None if bot4_meta_resolver is None else bot4_meta_resolver.lookup_by_github,
        ),
    )
    if text:
        lines.append("")
        lines.append(text)
    locs = [
        (str(path or "").strip(), int(line or 0))
        for path, line in locations
        if str(path or "").strip()
    ]
    if locs:
        lines.append("")
        lines.append("**Comments in this review:**")
        for path, line in locs:
            loc = f"{path}:{line}" if line > 0 else path
            lines.append(f"- `{loc}`")
    lines.append("")
    lines.append(REVERSE_META_START)
    return "\n".join(lines).rstrip() + "\n"


def _is_github_attribution_line(line: str) -> bool:
    """True for current ``@user on GitHub:`` or legacy ``[@user on GitHub]:``."""
    s = (line or "").strip()
    if s.startswith(">"):
        s = s[1:].strip()
    if s.startswith("[@") and s.endswith(" on GitHub]:"):
        return True
    if s.startswith("@") and s.endswith(" on GitHub:"):
        return True
    return False


def strip_reverse_github_wrapper(body: str) -> str:
    """Remove Bot2 reverse-sync wrapper from a GitCode note body for GitHub display."""
    text = (body or "").replace(REVERSE_META_START, "").strip()
    lines = text.splitlines()
    if lines and _is_github_attribution_line(lines[0]):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines.pop(0)
    # Drop trailing location / reply-fallback lines that Bot2 appended.
    while lines and not lines[-1].strip():
        lines.pop()
    cleaned: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("_Location: `") and stripped.endswith("`_"):
            continue
        if stripped.startswith("> 回复 @"):
            continue
        cleaned.append(line)
    return "\n".join(cleaned).strip()
