"""Deterministic naming for GitCode-native export branches and PR titles."""

from __future__ import annotations


def export_pr_title(
    *,
    gitcode_repo: str,
    gitcode_mr_id: int,
    gitcode_mr_title: str = "",
) -> str:
    """Mirror-style title: ``[mirror] gitcode_org/repo#123: original title``."""
    base = f"[mirror] {gitcode_repo}#{gitcode_mr_id}"
    title = (gitcode_mr_title or "").strip()
    if not title:
        return base
    if len(title) > 80:
        title = title[:77] + "..."
    return f"{base}: {title}"
