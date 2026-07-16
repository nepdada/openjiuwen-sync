"""GitHub issue payload filters for Bot3 reverse-sync guardrails."""

from __future__ import annotations


def is_github_pull_request_issue(payload: dict) -> bool:
    """Return True when a GitHub issue payload represents a PR-backed issue."""
    return "pull_request" in payload
