"""Detect GitHub PRs exported by Bot 0 so Bot 1 does not mirror them."""

from __future__ import annotations

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import PendingPR
from bot1_pr_mirror.state.base import StateStore
from shared.github_native_export import (
    DEFAULT_NATIVE_EXPORT_BRANCH_PREFIX,
    NATIVE_EXPORT_PR_MARKER,
)
from shared.logging.console import log


def is_probable_bot0_export_pr(
    *,
    head_ref: str,
    pr_body: str = "",
    export_branch_prefix: str = DEFAULT_NATIVE_EXPORT_BRANCH_PREFIX,
) -> bool:
    """Return True when a GitHub PR looks like a Bot 0 native export.

    Bot 0 export PRs use a dedicated branch prefix (``gitcode-mr-`` by default)
    and embed ``NATIVE_EXPORT_PR_MARKER`` in the PR body. They do not require
    Bot 1 to know Bot 0's GitHub fork mapping.
    """
    if NATIVE_EXPORT_PR_MARKER in (pr_body or ""):
        return True

    prefix = (export_branch_prefix or "").strip()
    branch = (head_ref or "").strip()
    return bool(prefix and branch.startswith(prefix))


def is_bot0_export_event(config: Bot1Config, event: PullRequestEvent) -> bool:
    if not config.skip_bot0_export_prs:
        return False
    return is_probable_bot0_export_pr(
        head_ref=event.head_ref,
        pr_body=event.pr_body,
        export_branch_prefix=config.bot0_export_branch_prefix,
    )


def is_bot0_export_pending(config: Bot1Config, pending: PendingPR) -> bool:
    if not config.skip_bot0_export_prs:
        return False
    return is_probable_bot0_export_pr(
        head_ref=pending.head_ref,
        pr_body=pending.pr_body,
        export_branch_prefix=config.bot0_export_branch_prefix,
    )


def purge_bot0_export_pending(config: Bot1Config, store: StateStore) -> int:
    """Remove Bot 0 export PRs from the pending queue."""
    if not config.skip_bot0_export_prs:
        return 0

    removed = 0
    for pending in store.list_pending_prs():
        if not is_bot0_export_pending(config, pending):
            continue
        store.remove_pending_pr(pending.state_key)
        removed += 1
        log(
            "bot1",
            f"removed bot0 export PR from pending pool {pending.state_key} "
            f"(head={pending.head_repo}:{pending.head_ref})",
        )
    return removed
