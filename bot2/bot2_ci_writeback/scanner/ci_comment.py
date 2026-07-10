"""Identify CodeArts CI result comments on GitCode mirror PRs.

The CI pipeline (``check.py``) posts an HTML table comment via
``GitCodeCommentHelper.create_comment()``. Mirror PRs may have many other
comments; Bot 2 incrementally syncs each unsynced CI result comment to GitHub.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

# GitCode CI bot account — always treat its comments as CI output.
OPENLIBING_CI_AUTHOR = "openLiBingCI"

# Comment sync strategies.
#   allowlist (legacy): only mirror comments that look like CodeArts CI output.
#   denylist  (default): mirror every comment EXCEPT known noise (see below).
SYNC_MODE_ALLOWLIST = "allowlist"
SYNC_MODE_DENYLIST = "denylist"


def normalize_sync_mode(raw: Optional[str]) -> str:
    value = (raw or "").strip().lower()
    if value in {"allowlist", "whitelist", "allow", "white", "ci-only", "ci_only"}:
        return SYNC_MODE_ALLOWLIST
    if value in {"denylist", "blacklist", "deny", "black"}:
        return SYNC_MODE_DENYLIST
    return SYNC_MODE_DENYLIST

# Rendered by check.py / check_gitcode_mock.py (comment.html, studio_comment.html).
CI_RESULT_ENTITIES = (
    "&#9989;SUCCESS",
    "&#10060;FAILED",
    "&#10060;NOT_FOUND",
)

CI_RESULT_UNICODE = (
    "✅SUCCESS",
    "❌FAILED",
    "❌NOT_FOUND",
)

# Link / log markers from GitCodeCommentHelper.
CI_LINK_MARKERS = (
    "点此跳转",
    "Click here",
    "See CHECK tab",
)

# Typical report URLs embedded in CI comments.
CI_REPORT_URL_MARKERS = (
    "openjiuwen-ci.obs",
    "openlibing.com/apps/entrycheck",
)

# Gate rows rendered into comment.html / studio_comment.html.
CI_GATE_MARKERS = (
    "codecheck",
    "anti_poison",
    "anti-poison",
    "sca",
    "unit test",
    "ruff",
    "npm_result",
)

# Never treat Bot 1 / Bot 2 system text as CI output.
EXCLUDED_SNIPPETS = (
    "bot1-mirror-meta",
    "bot2-ci-writeback",
    "github pr mirror for codearts ci",
)

_SUCCESS_RE = re.compile(r"(?:&#9989;|✅)\s*SUCCESS", re.IGNORECASE)
_FAILED_RE = re.compile(r"(?:&#10060;|❌)\s*(?:FAILED|NOT_FOUND)", re.IGNORECASE)

# --- Denylist (blacklist) mode ---------------------------------------------

# Distinctive substrings (matched case-insensitively, after stripping HTML
# tags) of comments that must NOT be mirrored to GitHub.
DENYLIST_SNIPPETS = (
    # Bot 1 / Bot 2 system text.
    "bot1-mirror-meta",
    "bot2-ci-writeback",
    "github pr mirror for codearts ci",
    # openJiuwen community welcome message ("欢迎来到 openJiuwen 社区 ...").
    "欢迎来到",
    # AtomGit AI assistant guide ("AtomGit AI 助手使用指南 ...").
    "atomgit ai 助手",
    # Review label feedback ("Review Code Feedback ... The label ... was added").
    "review code feedback",
    # Label-removal notification ("Notification ... removes the following label(s)").
    "removes the following label",
    # CLA signed successfully ("CLA 签署成功 ...").
    "cla 签署成功",
    # CLA signing guide ("CLA 签署引导 ...").
    "cla 签署引导",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
# A single bot command line, e.g. "/lgtm", "/approve", "/check-pr", "/ai review".
_SLASH_COMMAND_RE = re.compile(r"^/[a-z][a-z0-9\-]*(?:\s.*)?$", re.IGNORECASE)


def _strip_html(text: str) -> str:
    return _HTML_TAG_RE.sub(" ", text or "")


def _is_command_only_comment(body: str) -> bool:
    """True when every non-empty line is a slash command (e.g. ``/lgtm``).

    Handles multi-command comments such as ``/lgtm\n/approve``.
    """
    text = _strip_html(body).strip()
    if not text:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    return all(_SLASH_COMMAND_RE.match(line) for line in lines)


def is_denylisted_comment(body: str) -> bool:
    """Return True when ``body`` matches a blacklist rule and must not sync."""
    return denylist_block_reason(body) is not None


def denylist_block_reason(body: str) -> Optional[str]:
    """Return a short reason when ``body`` is denylisted, else ``None``."""
    text = (body or "").strip()
    if not text:
        return "empty_body"
    raw_lowered = text.lower()
    stripped_lowered = _strip_html(text).lower()
    for snippet in DENYLIST_SNIPPETS:
        if snippet in raw_lowered or snippet in stripped_lowered:
            return f"denylist_snippet:{snippet}"
    if _is_command_only_comment(text):
        return "denylist_command_only"
    return None


def allowlist_block_reason(comment: GitCodeComment) -> Optional[str]:
    """Return a short reason when allowlist mode would skip ``comment``."""
    if is_openlibing_ci_author(comment.author):
        if (comment.body or "").strip():
            return None
        return "allowlist_openlibing_empty"
    if is_ci_result_comment(comment.body):
        return None
    if not (comment.body or "").strip():
        return "allowlist_empty_body"
    return "allowlist_not_ci_output"


def comment_sync_decision(
    comment: GitCodeComment,
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> tuple[bool, str]:
    """Return ``(should_sync, reason)`` for display / probe tooling."""
    if mode == SYNC_MODE_DENYLIST:
        block = denylist_block_reason(comment.body)
        if block:
            return False, block
        return True, "sync_denylist"
    block = allowlist_block_reason(comment)
    if block:
        return False, block
    if is_openlibing_ci_author(comment.author):
        return True, "sync_allowlist_openlibing_ci"
    return True, "sync_allowlist_ci_output"


@dataclass(frozen=True)
class GitCodeComment:
    comment_id: str
    body: str
    created_at: str = ""
    source: str = ""
    author: str = ""
    author_id: str = ""
    discussion_id: str = ""
    parent_comment_id: str = ""
    is_reply: bool = False
    note_type: str = ""
    file_path: str = ""
    line: int = 0
    start_line: int = 0
    commit_sha: str = ""
    has_suggestion: bool = False


def is_openlibing_ci_author(author: str) -> bool:
    return (author or "").strip().lower() == OPENLIBING_CI_AUTHOR.lower()


def _has_result_status(text: str) -> bool:
    if any(entity in text for entity in CI_RESULT_ENTITIES):
        return True
    if any(marker in text for marker in CI_RESULT_UNICODE):
        return True
    if _SUCCESS_RE.search(text) or _FAILED_RE.search(text):
        return True
    return False


def is_ci_result_comment(body: str) -> bool:
    """Return True when ``body`` looks like a CodeArts CI pipeline comment."""
    text = (body or "").strip()
    if not text:
        return False

    lowered = text.lower()
    if any(snippet in lowered for snippet in EXCLUDED_SNIPPETS):
        return False

    if not _has_result_status(text):
        return False

    if any(marker in text for marker in CI_LINK_MARKERS):
        return True

    if any(marker in lowered for marker in CI_REPORT_URL_MARKERS):
        return True

    if "<table" in lowered or "<tr" in lowered:
        if any(gate in lowered for gate in CI_GATE_MARKERS):
            return True
        return True

    if any(gate in lowered for gate in CI_GATE_MARKERS):
        return True

    return False


def should_sync_comment(
    comment: GitCodeComment,
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> bool:
    """Return True when a comment should be synced to GitHub.

    - ``denylist`` (blacklist): sync everything except known noise, regardless
      of author. See :data:`DENYLIST_SNIPPETS` and :func:`is_denylisted_comment`.
    - ``allowlist`` (legacy): only sync CodeArts CI output or ``openLiBingCI``
      comments.
    """
    if mode == SYNC_MODE_DENYLIST:
        return not is_denylisted_comment(comment.body)
    if is_openlibing_ci_author(comment.author):
        return bool((comment.body or "").strip())
    return is_ci_result_comment(comment.body)


def comment_sort_key(comment: GitCodeComment) -> tuple[int, str, str]:
    """Thread roots first, then replies; stable within each group by time."""
    return (1 if comment.parent_comment_id else 0, comment.created_at, comment.comment_id)


def collect_syncable_comments(
    comments: Sequence[GitCodeComment],
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> list[GitCodeComment]:
    """Return syncable comments for writeback.

    Ordering guarantees:
    - Thread roots are written before their replies (even when other roots were
      posted in between on GitCode).
    - Within each group, comments are oldest-first by ``created_at``.
    """
    matches = [item for item in comments if should_sync_comment(item, mode=mode)]
    return sorted(matches, key=comment_sort_key)


def find_unsynced_comments(
    comments: Sequence[GitCodeComment],
    synced_ids: set[str],
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> list[GitCodeComment]:
    """Return syncable comments whose ids are not yet in ``synced_ids``."""
    return [
        item
        for item in collect_syncable_comments(comments, mode=mode)
        if item.comment_id not in synced_ids
    ]


def find_latest_ci_comment(
    comments: Sequence[GitCodeComment],
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> Optional[GitCodeComment]:
    """Return the newest syncable comment, or None."""
    matches = collect_syncable_comments(comments, mode=mode)
    if not matches:
        return None
    return matches[-1]
