"""Retention prune helper for Bot 0 state."""

from __future__ import annotations

import traceback

from bot0_gitcode_sync.state.store import StatePruneStats, StateStore
from shared.logging.console import log


def prune_bot0_state(store: StateStore, *, retention_days: int) -> StatePruneStats:
    days = int(retention_days)
    if days <= 0:
        return StatePruneStats()
    try:
        stats = store.prune_stale_state(retention_days=days)
    except Exception:
        log("bot0", f"state prune failed\n{traceback.format_exc()}")
        return StatePruneStats()
    if stats.any_removed:
        log(
            "bot0",
            "state prune "
            f"native_exports={stats.removed_native_exports} "
            f"comment_jobs={stats.removed_comment_sync_jobs} "
            f"retention_days={days}",
        )
    return stats
