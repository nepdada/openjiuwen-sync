"""Query interface for Bot 2 and operators."""

from __future__ import annotations

from typing import Any, Optional

from bot1_pr_mirror.state.base import StateStore


def query_by_github_pr(
    store: StateStore,
    *,
    github_repo: str,
    github_pr: int,
) -> Optional[dict[str, Any]]:
    record = store.find_by_github_pr(github_repo, github_pr)
    return record.to_dict() if record else None


def query_by_head_sha(store: StateStore, head_sha: str) -> list[dict[str, Any]]:
    target = head_sha.strip().lower()
    return [
        record.to_dict()
        for record in store.list_active_syncs()
        if (record.last_head_sha or "").strip().lower() == target
    ]


def list_active(store: StateStore) -> list[dict[str, Any]]:
    return [record.to_dict() for record in store.list_active_syncs()]
