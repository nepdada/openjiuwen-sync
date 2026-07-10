"""Map GitCode diff line anchors onto GitHub PR review-comment positions."""

from __future__ import annotations

import re
from typing import Optional

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def commentable_lines_in_patch(patch: str, *, side: str = "RIGHT") -> list[int]:
    """Line numbers in a unified diff hunk that accept review comments on ``side``."""
    resolved_side = (side or "RIGHT").strip().upper()
    if resolved_side not in {"LEFT", "RIGHT"}:
        resolved_side = "RIGHT"

    if not patch:
        return []

    lines: list[int] = []
    new_line = 0
    old_line = 0
    for raw in patch.splitlines():
        if raw.startswith("@@"):
            match = _HUNK_RE.match(raw)
            if not match:
                continue
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            continue
        if raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            if resolved_side == "RIGHT":
                lines.append(new_line)
            new_line += 1
            continue
        if raw.startswith("-"):
            if resolved_side == "LEFT":
                lines.append(old_line)
            old_line += 1
            continue
        if resolved_side == "RIGHT":
            lines.append(new_line)
        if resolved_side == "LEFT":
            lines.append(old_line)
        new_line += 1
        old_line += 1
    return lines


def nearest_commentable_line(
    patch: str,
    line: int,
    *,
    side: str = "RIGHT",
) -> Optional[int]:
    """Pick the closest in-diff line when GitCode's anchor is outside the PR hunk."""
    if line <= 0:
        return None
    valid = commentable_lines_in_patch(patch, side=side)
    if not valid:
        return None
    if line in valid:
        return line
    return min(valid, key=lambda candidate: abs(candidate - line))


def is_unresolved_line_error(exc: object) -> bool:
    response = getattr(exc, "response", None)
    if response is None or getattr(response, "status_code", None) != 422:
        return False
    try:
        payload = response.json()
    except Exception:
        return False
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return False
    for item in errors:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "")
        message = str(item.get("message") or "").lower()
        if "line" in field and "could not be resolved" in message:
            return True
    return False
