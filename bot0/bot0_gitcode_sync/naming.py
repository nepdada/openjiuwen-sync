"""Deterministic naming for GitCode-native export branches and PR titles."""

from __future__ import annotations

_GITHUB_PR_TITLE_MAX = 256


def export_pr_title(
    *,
    gitcode_mr_id: int,
    gitcode_mr_title: str = "",
) -> str:
    """GitHub PR title for a native export: reuse the GitCode MR title when possible."""
    title = (gitcode_mr_title or "").strip()
    if not title:
        return f"#{gitcode_mr_id}"
    if len(title) > _GITHUB_PR_TITLE_MAX:
        return title[: _GITHUB_PR_TITLE_MAX - 3] + "..."
    return title
