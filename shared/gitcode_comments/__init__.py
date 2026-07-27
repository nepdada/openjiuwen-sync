"""Shared GitCode MR comment loading, filtering, and GitHub formatting."""

from shared.gitcode_comments.format import (
    META_START,
    format_writeback_comment,
    neutralize_github_hash_autolinks,
    strip_forward_writeback_wrapper,
)
from shared.gitcode_comments.loader import list_merge_request_comments
from shared.gitcode_comments.review import (
    is_review_comment_target,
    should_use_github_review_comment,
)
from shared.gitcode_comments.rules import (
    DENYLIST_SNIPPETS,
    OPENLIBING_CI_AUTHOR,
    SYNC_MODE_ALLOWLIST,
    SYNC_MODE_DENYLIST,
    GitCodeComment,
    collect_syncable_comments,
    comment_sort_key,
    comment_sync_decision,
    find_latest_ci_comment,
    find_unsynced_comments,
    is_bare_ci_pipeline_comment,
    is_ci_result_comment,
    is_command_only_comment,
    is_denylisted_comment,
    is_openlibing_ci_author,
    normalize_sync_mode,
    should_sync_comment,
)

__all__ = [
    "DENYLIST_SNIPPETS",
    "META_START",
    "OPENLIBING_CI_AUTHOR",
    "SYNC_MODE_ALLOWLIST",
    "SYNC_MODE_DENYLIST",
    "GitCodeComment",
    "collect_syncable_comments",
    "comment_sort_key",
    "comment_sync_decision",
    "find_latest_ci_comment",
    "find_unsynced_comments",
    "format_writeback_comment",
    "is_bare_ci_pipeline_comment",
    "is_ci_result_comment",
    "is_command_only_comment",
    "is_denylisted_comment",
    "is_openlibing_ci_author",
    "is_review_comment_target",
    "list_merge_request_comments",
    "neutralize_github_hash_autolinks",
    "normalize_sync_mode",
    "should_sync_comment",
    "should_use_github_review_comment",
    "strip_forward_writeback_wrapper",
]
