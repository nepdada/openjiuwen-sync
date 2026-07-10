"""Classify transient vs permanent errors for selective retries."""

from __future__ import annotations

import httpx


def is_transient_github_error(exc: BaseException) -> bool:
    """Return True for GitHub API/network errors that may succeed on retry."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in {429, 500, 502, 503, 504}
    if isinstance(exc, httpx.RequestError):
        return True
    return False


def is_transient_git_sync_error(message: str) -> bool:
    """Return True for transient ``git push``/``git fetch`` failures."""
    text = (message or "").lower()
    if not text:
        return False

    permanent_markers = (
        "not allowed to push",
        "permission denied",
        "authentication failed",
        "invalid username or password",
        "repository not found",
        "does not appear to be a git repository",
    )
    if any(marker in text for marker in permanent_markers):
        return False
    if "403" in text:
        return False

    transient_markers = (
        "429",
        "500",
        "502",
        "503",
        "504",
        "timeout",
        "timed out",
        "connection reset",
        "connection refused",
        "connection aborted",
        "unexpected disconnect",
        "eof",
        "unable to access",
        "temporarily unavailable",
        "could not resolve host",
    )
    return any(marker in text for marker in transient_markers)
