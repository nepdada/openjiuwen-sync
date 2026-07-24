"""Detect GitHub PRs created by Bot 4 so Bot 1 does not mirror them."""

from __future__ import annotations

from typing import Iterable, Sequence

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import PendingPR
from bot1_pr_mirror.state.base import StateStore
from shared.bot4_pr_sync import SYNC_MANAGED_LABEL, has_bot4_meta
from shared.logging.console import log


def _normalize_labels(labels: Iterable[str]) -> set[str]:
    return {str(label).strip() for label in labels if str(label).strip()}


def is_probable_bot4_sync_pr(
    *,
    pr_body: str = "",
    labels: Sequence[str] = (),
    sync_managed_label: str = SYNC_MANAGED_LABEL,
) -> bool:
    """Return True when a GitHub PR looks like a Bot 4 open-PR sync.

    Primary: ``bot4-pr-sync-meta`` in the PR body.
    Auxiliary: ``sync-managed`` label.
    """
    if has_bot4_meta(pr_body):
        return True
    return bool(sync_managed_label and sync_managed_label in _normalize_labels(labels))


def is_bot4_sync_event(config: Bot1Config, event: PullRequestEvent) -> bool:
    if not config.skip_bot4_sync_prs:
        return False
    return is_probable_bot4_sync_pr(
        pr_body=event.pr_body,
        labels=getattr(event, "labels", ()) or (),
        sync_managed_label=config.bot4_sync_managed_label,
    )


def is_bot4_sync_pending(config: Bot1Config, pending: PendingPR) -> bool:
    if not config.skip_bot4_sync_prs:
        return False
    return is_probable_bot4_sync_pr(
        pr_body=pending.pr_body,
        labels=(),
        sync_managed_label=config.bot4_sync_managed_label,
    )


def purge_bot4_sync_pending(config: Bot1Config, store: StateStore) -> int:
    """Remove Bot 4 sync PRs from the pending queue."""
    if not config.skip_bot4_sync_prs:
        return 0

    removed = 0
    for pending in store.list_pending_prs():
        if not is_bot4_sync_pending(config, pending):
            continue
        store.remove_pending_pr(pending.state_key)
        removed += 1
        log(
            "bot1",
            f"removed bot4 sync PR from pending pool {pending.state_key} "
            f"(head={pending.head_repo}:{pending.head_ref})",
        )
    return removed
