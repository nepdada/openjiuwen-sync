"""Detect GitCode diff review comments that map to GitHub pull review comments."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_SUGGESTION_FENCE_RE = re.compile(r"```suggestion\b", re.IGNORECASE)


@dataclass(frozen=True)
class ReviewCommentAnchor:
    file_path: str
    line: int
    start_line: int = 0
    commit_sha: str = ""
    side: str = "RIGHT"


def has_suggestion_markup(body: str) -> bool:
    return bool(_SUGGESTION_FENCE_RE.search(body or ""))


def has_suggestion_payload(body: str, suggestions: object | None = None) -> bool:
    if has_suggestion_markup(body):
        return True
    if isinstance(suggestions, list) and suggestions:
        return any(
            isinstance(item, dict) and (item.get("to") or item.get("from"))
            for item in suggestions
        )
    return False


def parse_review_anchor(
    *,
    position: object | None = None,
    diff_file: str = "",
    file_path: str = "",
    line: object | None = None,
    new_line: object | None = None,
    start_new_line: object | None = None,
    commit_id: str = "",
) -> Optional[ReviewCommentAnchor]:
    pos = position if isinstance(position, dict) else {}
    new_path = str(pos.get("new_path") or "").strip()
    old_path = str(pos.get("old_path") or "").strip()
    fallback_path = str(diff_file or file_path or "").strip()

    new_line_resolved = _positive_int(new_line)
    if new_line_resolved is None:
        new_line_resolved = _positive_int(pos.get("new_line"))
    old_line_resolved = _positive_int(pos.get("old_line"))
    generic_line = _positive_int(line)

    start_new = _positive_int(start_new_line)
    if start_new is None:
        start_new = _positive_int(pos.get("start_new_line"))
    start_old = _positive_int(pos.get("start_old_line"))

    sha = (
        str(commit_id or "").strip()
        or str(pos.get("head_sha") or pos.get("version_sha") or pos.get("verified_sha") or "").strip()
    )

    if new_line_resolved is not None:
        path = new_path or fallback_path
        if not path:
            return None
        return ReviewCommentAnchor(
            file_path=path,
            line=new_line_resolved,
            start_line=start_new or 0,
            commit_sha=sha,
            side="RIGHT",
        )

    if old_line_resolved is not None:
        path = old_path or fallback_path
        if not path:
            return None
        return ReviewCommentAnchor(
            file_path=path,
            line=old_line_resolved,
            start_line=start_old or 0,
            commit_sha=sha,
            side="LEFT",
        )

    if generic_line is not None and fallback_path:
        return ReviewCommentAnchor(
            file_path=fallback_path,
            line=generic_line,
            start_line=start_new or 0,
            commit_sha=sha,
            side="RIGHT",
        )

    return None


def anchor_from_comment(comment: object) -> Optional[ReviewCommentAnchor]:
    file_path = str(getattr(comment, "file_path", "") or "").strip()
    line = _positive_int(getattr(comment, "line", None))
    start_line = _positive_int(getattr(comment, "start_line", None))
    commit_sha = str(getattr(comment, "commit_sha", "") or "").strip()
    side = str(getattr(comment, "review_side", "") or "RIGHT").strip().upper() or "RIGHT"
    if not file_path or line is None:
        return None
    return ReviewCommentAnchor(
        file_path=file_path,
        line=line,
        start_line=start_line or 0,
        commit_sha=commit_sha,
        side=side,
    )


_DIFF_NOTE_TYPES = frozenset({"diff_comment", "diffnote", "diff_note"})


def is_diff_review_note(comment: object) -> bool:
    note_type = str(getattr(comment, "note_type", "") or "").strip().lower().replace("-", "_")
    if note_type in _DIFF_NOTE_TYPES:
        return True
    source = str(getattr(comment, "source", "") or "").lower()
    return "diff" in source and "comment" in source


def is_review_comment_target(comment: object) -> bool:
    anchor = anchor_from_comment(comment)
    if anchor is None:
        return False
    if bool(getattr(comment, "has_suggestion", False)):
        return True
    return is_diff_review_note(comment)


def should_use_github_review_comment(comment: object, *, parent_is_review: bool) -> bool:
    if bool(getattr(comment, "use_review_comment", False)):
        return True
    if is_review_comment_target(comment):
        return True
    parent_id = (
        getattr(comment, "parent_comment_id", None)
        or getattr(comment, "parent_gitcode_comment_id", None)
        or ""
    )
    if parent_is_review and bool(str(parent_id).strip()):
        return True
    return False


def _positive_int(value: object | None) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
