"""Deterministic naming for mirror branches and PR titles."""

from __future__ import annotations

MIRROR_BRANCH_PREFIX = "github-pr-"
SHA_SUFFIX_LEN = 7


def sha_branch_suffix(head_sha: str, *, length: int = SHA_SUFFIX_LEN) -> str:
    """Short SHA suffix for unique branch names."""
    normalized = (head_sha or "").strip().lower()
    if not normalized:
        raise ValueError("head_sha is required for mirror branch naming")
    return normalized[:length]


def mirror_branch_name(github_pr: int, head_sha: str = "") -> str:
    """Return stable mirror branch ``github-pr-{n}`` (one branch per GitHub PR)."""
    del head_sha  # kept for call-site compatibility; branch no longer includes sha
    if github_pr <= 0:
        raise ValueError(f"invalid github_pr: {github_pr}")
    return f"{MIRROR_BRANCH_PREFIX}{github_pr}"


def mirror_pr_title(
    *,
    github_repo: str,
    github_pr: int,
    head_sha: str = "",
    github_pr_title: str = "",
) -> str:
    """Stable mirror MR title without commit SHA (SHA lives in description metadata)."""
    del head_sha  # kept for call-site compatibility
    base = f"[mirror] {github_repo}#{github_pr}"
    title = (github_pr_title or "").strip()
    if not title:
        return base
    if len(title) > 80:
        title = title[:77] + "..."
    return f"{base}: {title}"
