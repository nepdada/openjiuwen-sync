"""Select GitCode MR comments for Bot0 background issue-comment sync.

Content allow/deny rules come from :mod:`shared.gitcode_comments.rules` — the same
blacklist/whitelist logic Bot 2 uses (:func:`collect_syncable_comments` /
:func:`should_sync_comment`). Bot 0 only adds transport constraints on top because
this worker posts plain GitHub issue comments (no pull review comments).
"""

from __future__ import annotations

import re
from typing import Sequence

from shared.gitcode_comments.review import is_diff_review_note
from shared.gitcode_comments.rules import (
    GitCodeComment,
    collect_syncable_comments,
    comment_sort_key,
    is_openlibing_ci_author,
    should_sync_comment,
)

_SYSTEM_MESSAGE_SNIPPETS = (
    "changed this line",
    "resolved all threads",
    "marked this conversation as resolved",
    "marked as outdated",
    "outdated diff",
    "resolved this thread",
    "added this suggestion",
    "applied this suggestion",
)

_BOT_AUTHOR_RE = re.compile(r"(?:bot|ci)$", re.IGNORECASE)


def is_system_message(body: str) -> bool:
    text = (body or "").strip().lower()
    if not text:
        return True
    return any(snippet in text for snippet in _SYSTEM_MESSAGE_SNIPPETS)


def is_bot_author(author: str) -> bool:
    name = (author or "").strip()
    if not name:
        return False
    if is_openlibing_ci_author(name):
        return True
    lowered = name.lower()
    if lowered.endswith("-bot") or lowered.endswith("_bot"):
        return True
    return bool(_BOT_AUTHOR_RE.search(lowered))


def is_issue_thread_comment(comment: GitCodeComment) -> bool:
    """True when the comment can be posted as a GitHub issue/PR conversation comment."""
    if comment.file_path or comment.line > 0:
        return False
    if is_diff_review_note(comment):
        return False
    note_type = (comment.note_type or "").strip().lower().replace("-", "_")
    if note_type in {"diff_comment", "diffnote", "diff_note"}:
        return False
    source = (comment.source or "").lower()
    if "diff" in source and "comment" in source:
        return False
    return True


def passes_transport_filters(
    comment: GitCodeComment,
    *,
    include_bot_comments: bool,
    skip_system_messages: bool,
) -> bool:
    if not is_issue_thread_comment(comment):
        return False
    if skip_system_messages and is_system_message(comment.body):
        return False
    if not include_bot_comments and is_bot_author(comment.author):
        return False
    return True


def should_sync_background_comment(
    comment: GitCodeComment,
    *,
    mode: str,
    include_bot_comments: bool,
    skip_system_messages: bool,
    apply_transport_filters: bool = True,
) -> bool:
    if not should_sync_comment(comment, mode=mode):
        return False
    if not apply_transport_filters:
        return True
    return passes_transport_filters(
        comment,
        include_bot_comments=include_bot_comments,
        skip_system_messages=skip_system_messages,
    )


def collect_background_sync_comments(
    comments: Sequence[GitCodeComment],
    *,
    mode: str,
    include_bot_comments: bool,
    skip_system_messages: bool,
    apply_transport_filters: bool = True,
) -> list[GitCodeComment]:
    """Return comments to sync using Bot2 shared rules and optional Bot0 transport filters."""
    syncable = collect_syncable_comments(comments, mode=mode)
    if not apply_transport_filters:
        return sorted(syncable, key=comment_sort_key)
    matches = [
        item
        for item in syncable
        if passes_transport_filters(
            item,
            include_bot_comments=include_bot_comments,
            skip_system_messages=skip_system_messages,
        )
    ]
    return sorted(matches, key=comment_sort_key)
