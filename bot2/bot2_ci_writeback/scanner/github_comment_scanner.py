"""Select GitHub PR comments eligible for reverse sync to GitCode."""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.writeback.github_comment_format import REVERSE_META_START

FORWARD_META = "<!-- bot2-ci-writeback -->"
BOT1_META = "bot1-mirror-meta"
BOT1_CLA_GUIDANCE = "bot1-cla-guidance"

LOOP_MARKERS = (
    REVERSE_META_START,
    "bot2-ci-writeback",
    "bot2-github-comment-sync",
    BOT1_META,
    BOT1_CLA_GUIDANCE,
)

# Always skipped on GitHub → GitCode (case-insensitive). Env BOT2_GITHUB_BOT_LOGINS adds more.
DEFAULT_GITHUB_BOT_LOGINS = frozenset(
    {
        "claassistant",
    }
)

# Bot accounts that ARE reverse-synced (Copilot PR review comments).
ALLOWED_GITHUB_BOT_LOGINS = frozenset(
    {
        "copilot",
        "copilot-pull-request-reviewer[bot]",
    }
)


def is_allowed_github_bot_author(author: str) -> bool:
    """Return True when a Bot/[bot] login is explicitly allowlisted (e.g. Copilot)."""
    lowered = (author or "").strip().lower()
    if not lowered:
        return False
    if lowered in ALLOWED_GITHUB_BOT_LOGINS:
        return True
    # Future Copilot App login variants.
    return "copilot" in lowered and lowered.endswith("[bot]")


def is_github_bot_author(
    author: str,
    author_type: str = "User",
    *,
    extra_bot_logins: frozenset[str] | set[str] = frozenset(),
) -> bool:
    login = (author or "").strip()
    if not login:
        return True
    if is_allowed_github_bot_author(login):
        return False
    if (author_type or "").strip().lower() == "bot":
        return True
    lowered = login.lower()
    if lowered.endswith("[bot]"):
        return True
    blocked = {item.lower() for item in DEFAULT_GITHUB_BOT_LOGINS} | {
        item.lower() for item in extra_bot_logins
    }
    return lowered in blocked


def should_sync_github_comment(
    comment: GitHubPRComment,
    *,
    synced_ids: set[str],
    extra_bot_logins: frozenset[str] | set[str] = frozenset(),
) -> tuple[bool, str]:
    comment_id = str(comment.comment_id)
    if comment_id in synced_ids:
        return False, "already_synced"
    if not (comment.body or "").strip():
        return False, "empty_body"
    lowered = comment.body.lower()
    for marker in LOOP_MARKERS:
        if marker.lower() in lowered:
            return False, f"loop_marker:{marker}"
    if is_github_bot_author(
        comment.author,
        comment.author_type,
        extra_bot_logins=extra_bot_logins,
    ):
        return False, "bot_author"
    return True, "ok"


def filter_github_comments(
    comments: Sequence[GitHubPRComment],
    *,
    synced_ids: set[str],
    extra_bot_logins: frozenset[str] | set[str] = frozenset(),
) -> list[GitHubPRComment]:
    selected: list[GitHubPRComment] = []
    for comment in comments:
        ok, _reason = should_sync_github_comment(
            comment,
            synced_ids=synced_ids,
            extra_bot_logins=extra_bot_logins,
        )
        if ok:
            selected.append(comment)
    return selected


def order_parents_before_children(
    comments: Iterable[GitHubPRComment],
) -> list[GitHubPRComment]:
    items = list(comments)
    by_id = {item.comment_id: item for item in items}
    ordered: list[GitHubPRComment] = []
    seen: set[int] = set()

    def visit(comment: GitHubPRComment) -> None:
        if comment.comment_id in seen:
            return
        parent_id = comment.in_reply_to
        if parent_id is not None and parent_id in by_id:
            visit(by_id[parent_id])
        seen.add(comment.comment_id)
        ordered.append(comment)

    for comment in items:
        visit(comment)
    return ordered


def parse_issue_comment_payload(raw: dict) -> Optional[GitHubPRComment]:
    try:
        comment_id = int(raw.get("id"))
    except (TypeError, ValueError):
        return None
    user = raw.get("user") or {}
    in_reply = raw.get("in_reply_to_id") or raw.get("in_reply_to")
    reply_to: Optional[int]
    try:
        reply_to = int(in_reply) if in_reply is not None else None
    except (TypeError, ValueError):
        reply_to = None
    return GitHubPRComment(
        comment_id=comment_id,
        body=str(raw.get("body") or ""),
        author=str(user.get("login") or ""),
        author_type=str(user.get("type") or "User"),
        is_review=False,
        in_reply_to=reply_to,
        created_at=str(raw.get("created_at") or ""),
    )


def parse_review_comment_payload(raw: dict) -> Optional[GitHubPRComment]:
    try:
        comment_id = int(raw.get("id"))
    except (TypeError, ValueError):
        return None
    user = raw.get("user") or {}
    in_reply = raw.get("in_reply_to_id") or raw.get("in_reply_to")
    reply_to: Optional[int]
    try:
        reply_to = int(in_reply) if in_reply is not None else None
    except (TypeError, ValueError):
        reply_to = None
    line_raw = raw.get("line") or raw.get("original_line") or 0
    try:
        line = int(line_raw or 0)
    except (TypeError, ValueError):
        line = 0
    return GitHubPRComment(
        comment_id=comment_id,
        body=str(raw.get("body") or ""),
        author=str(user.get("login") or ""),
        author_type=str(user.get("type") or "User"),
        is_review=True,
        in_reply_to=reply_to,
        path=str(raw.get("path") or ""),
        line=line,
        commit_id=str(raw.get("commit_id") or raw.get("original_commit_id") or ""),
        side=str(raw.get("side") or "RIGHT"),
        created_at=str(raw.get("created_at") or ""),
    )
