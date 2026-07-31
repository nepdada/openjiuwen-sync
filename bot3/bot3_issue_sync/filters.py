"""GitHub issue payload filters for Bot3 reverse-sync guardrails."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Default GitCode → GitHub create skip list. openJiuwen security issues use the
# English catalog title ``Security-Bug``; ``安全漏洞`` / ``security bug`` cover
# Chinese labels and hyphen/spacing variants after normalization.
DEFAULT_SKIP_ISSUE_TYPES: frozenset[str] = frozenset(
    {"安全漏洞", "Security-Bug", "security bug"}
)


def normalize_issue_type(value: str) -> str:
    """Lowercase and collapse hyphen/underscore/space variants for matching."""
    text = value.strip().lower().replace("_", " ").replace("-", " ")
    return " ".join(text.split())


def is_skipped_issue_type(
    issue_type: str | None,
    skip_types: Iterable[str] | None = None,
) -> bool:
    """Return True when ``issue_type`` matches a configured skip entry."""
    if not issue_type or not str(issue_type).strip():
        return False
    configured = (
        DEFAULT_SKIP_ISSUE_TYPES
        if skip_types is None
        else frozenset(t for t in skip_types if str(t).strip())
    )
    if not configured:
        return False
    needle = normalize_issue_type(str(issue_type))
    return needle in {normalize_issue_type(t) for t in configured}


def is_security_hole_flag(value: Any) -> bool:
    """Return True for GitCode ``security_hole`` truthy form/API values."""
    if value is True or value == 1:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y", "on"}
    return False


def is_confidential_visibility(value: Any) -> bool:
    """Return True when GitCode marks the issue confidential/private."""
    if value is None or isinstance(value, bool):
        return False
    text = str(value).strip().lower()
    return text in {"confidential", "private", "security", "security_hole"}


def is_security_issue(
    *,
    issue_type: str | None = None,
    skip_types: Iterable[str] | None = None,
    security_hole: Any = None,
    visibility_reason: Any = None,
) -> bool:
    """Skip/halt when type matches or the issue is confidential/security.

    Webhook signal is usually ``confidential: true`` (Confidential Issue Hook)
    or ``event_type=confidential_issue``; REST GET may expose
    ``visibility_reason='confidential'`` instead of ``security_hole``.
    """
    return (
        is_skipped_issue_type(issue_type, skip_types)
        or is_security_hole_flag(security_hole)
        or security_hole is True
        or is_confidential_visibility(visibility_reason)
    )


def is_github_pull_request_issue(payload: dict) -> bool:
    """Return True when a GitHub issue payload represents a PR-backed issue."""
    return "pull_request" in payload
