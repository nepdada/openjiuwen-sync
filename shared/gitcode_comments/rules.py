"""Identify GitCode MR comments that should be mirrored to GitHub."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

OPENLIBING_CI_AUTHOR = "openLiBingCI"

SYNC_MODE_ALLOWLIST = "allowlist"
SYNC_MODE_DENYLIST = "denylist"


def normalize_sync_mode(raw: Optional[str]) -> str:
    value = (raw or "").strip().lower()
    if value in {"allowlist", "whitelist", "allow", "white", "ci-only", "ci_only"}:
        return SYNC_MODE_ALLOWLIST
    if value in {"denylist", "blacklist", "deny", "black"}:
        return SYNC_MODE_DENYLIST
    return SYNC_MODE_DENYLIST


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

CI_LINK_MARKERS = (
    "点此跳转",
    "Click here",
    "See CHECK tab",
)

CI_REPORT_URL_MARKERS = (
    "openjiuwen-ci.obs",
    "openlibing.com/apps/entrycheck",
)

CI_GATE_MARKERS = (
    "codecheck",
    "anti_poison",
    "anti-poison",
    "sca",
    "unit test",
    "ruff",
    "npm_result",
)

EXCLUDED_SNIPPETS = (
    "bot1-mirror-meta",
    "bot4-pr-sync-meta",
    "bot2-ci-writeback",
    "bot2-github-comment-sync",
    "github pr mirror for codearts ci",
)

_SUCCESS_RE = re.compile(r"(?:&#9989;|✅)\s*SUCCESS", re.IGNORECASE)
_FAILED_RE = re.compile(r"(?:&#10060;|❌)\s*(?:FAILED|NOT_FOUND)", re.IGNORECASE)

DENYLIST_SNIPPETS = (
    "bot1-mirror-meta",
    "bot4-pr-sync-meta",
    "bot2-ci-writeback",
    "bot2-github-comment-sync",
    "github pr mirror for codearts ci",
    "欢迎来到",
    "atomgit ai 助手",
    "review code feedback",
    "removes the following label",
    "cla 签署成功",
    "cla 签署引导",
    "cla 签署指导手册",
    "添加 cla 标签失败",
    "pr merge failed",
    "the pipeline(pipeline number:",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_BLOCKQUOTE_RE = re.compile(
    r"<blockquote\b[^>]*>.*?</blockquote>",
    re.IGNORECASE | re.DOTALL,
)
_SLASH_COMMAND_RE = re.compile(r"^/[a-z][a-z0-9\-]*(?:\s.*)?$", re.IGNORECASE)

# Bare tokens (no leading '/') that are still treated as command-only comments.
BARE_COMMAND_TOKENS = frozenset(
    {
        "ci-pipeline",
        "ci-pipeline-enterprise",
    }
)

# Bare CI trigger commands posted with ``CI-PIPELINE-TOKEN`` on reverse sync.
BARE_CI_PIPELINE_TOKENS = frozenset(
    {
        "ci-pipeline",
        "ci-pipeline-enterprise",
    }
)


def _strip_html(text: str) -> str:
    return _HTML_TAG_RE.sub(" ", text or "")


def text_outside_quotes(body: str) -> str:
    """Return comment text with markdown/HTML blockquotes removed.

    Used so quoting a Bot2-mirrored note (which embeds sync markers) does not
    look like Bot2 self-sync / denylist noise.
    """
    without_html_quotes = _HTML_BLOCKQUOTE_RE.sub(" ", body or "")
    lines: list[str] = []
    for line in without_html_quotes.splitlines():
        if line.lstrip().startswith(">"):
            continue
        lines.append(line)
    return "\n".join(lines)


def _is_command_line(line: str) -> bool:
    text = (line or "").strip()
    if not text:
        return False
    if _SLASH_COMMAND_RE.match(text):
        return True
    return text.lower() in BARE_COMMAND_TOKENS


def is_command_only_comment(body: str) -> bool:
    """True when every non-empty line is a slash command or known bare command.

    Used by forward denylist (skip GitCode→GitHub) and reverse formatting
    (post GitHub→GitCode without attribution/marker so GitCode bots can parse).
    """
    text = _strip_html(body).strip()
    if not text:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    return all(_is_command_line(line) for line in lines)


def is_bare_ci_pipeline_comment(body: str) -> bool:
    """True for a single bare CI pipeline trigger line (no leading slash).

    Matches ``ci-pipeline`` and ``ci-pipeline-enterprise``. Used when Bot2
    should post with ``CI-PIPELINE-TOKEN`` instead of the default GitCode token.
    """
    text = _strip_html(body).strip()
    if not text:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return len(lines) == 1 and lines[0].lower() in BARE_CI_PIPELINE_TOKENS


def is_denylisted_comment(body: str) -> bool:
    return denylist_block_reason(body) is not None


def denylist_block_reason(body: str) -> Optional[str]:
    text = (body or "").strip()
    if not text:
        return "empty_body"
    # Snippets inside quotes (e.g. quoted bot2-github-comment-sync) must not block.
    check_text = text_outside_quotes(text).strip() or text
    raw_lowered = check_text.lower()
    stripped_lowered = _strip_html(check_text).lower()
    for snippet in DENYLIST_SNIPPETS:
        if snippet in raw_lowered or snippet in stripped_lowered:
            return f"denylist_snippet:{snippet}"
    if is_command_only_comment(text):
        return "denylist_command_only"
    return None


def allowlist_block_reason(comment: GitCodeComment) -> Optional[str]:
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
    review_side: str = "RIGHT"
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
    if mode == SYNC_MODE_DENYLIST:
        return not is_denylisted_comment(comment.body)
    if is_openlibing_ci_author(comment.author):
        return bool((comment.body or "").strip())
    return is_ci_result_comment(comment.body)


def comment_sort_key(comment: GitCodeComment) -> tuple[int, str, str]:
    return (1 if comment.parent_comment_id else 0, comment.created_at, comment.comment_id)


def collect_syncable_comments(
    comments: Sequence[GitCodeComment],
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> list[GitCodeComment]:
    matches = [item for item in comments if should_sync_comment(item, mode=mode)]
    return sorted(matches, key=comment_sort_key)


def find_unsynced_comments(
    comments: Sequence[GitCodeComment],
    synced_ids: set[str],
    *,
    mode: str = SYNC_MODE_ALLOWLIST,
) -> list[GitCodeComment]:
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
    matches = collect_syncable_comments(comments, mode=mode)
    if not matches:
        return None
    return matches[-1]
