"""Prune old bot1 state: cleaned syncs, orphan pending, stale deliveries."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_pr_gate import GitHubPRGate
from bot1_pr_mirror.github_retry import call_github_with_retry
from bot1_pr_mirror.models.state import PendingPR
from bot1_pr_mirror.state import JsonFileStateStore
from shared.logging.console import log

_split_github_repo = GitHubPRClient.split_repo


@dataclass
class PruneStats:
    removed_cleaned_syncs: int = 0
    removed_orphan_pending: int = 0
    removed_deliveries: int = 0
    orphan_pending_reasons: dict[str, int] = field(default_factory=dict)

    @property
    def any_removed(self) -> bool:
        return (
            self.removed_cleaned_syncs
            + self.removed_orphan_pending
            + self.removed_deliveries
        ) > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "removed_cleaned_syncs": self.removed_cleaned_syncs,
            "removed_orphan_pending": self.removed_orphan_pending,
            "removed_deliveries": self.removed_deliveries,
            "orphan_pending_reasons": dict(self.orphan_pending_reasons),
        }


def is_orphan_pending(
    pending: PendingPR,
    config: Bot1Config,
) -> tuple[bool, str]:
    if config.resolve_mirror(pending.github_repo) is None:
        return True, "unmapped_github_repo"

    owner, repo = _split_github_repo(pending.github_repo)
    try:
        def _run(token: str) -> dict:
            with GitHubPRGate(
                owner,
                repo,
                pending.github_pr,
                token,
                timeout=config.github_api_timeout_seconds,
            ) as gate:
                return gate.get_pr()

        pr = call_github_with_retry(
            config,
            _run,
            log_label=f"orphan check {pending.state_key}",
            github_repo=pending.github_repo,
        )
        if pr.get("state") != "open":
            return True, "pr_not_open"
    except httpx.HTTPStatusError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            return True, "pr_not_found"
        raise
    return False, ""


def _select_orphan_pending(
    pending_list: list[PendingPR],
    config: Bot1Config,
) -> tuple[set[str], dict[str, int]]:
    keys: set[str] = set()
    reasons: dict[str, int] = {}
    for pending in pending_list:
        is_orphan, reason = is_orphan_pending(pending, config)
        if not is_orphan:
            continue
        keys.add(pending.state_key)
        reasons[reason] = reasons.get(reason, 0) + 1
    return keys, reasons


def prune_bot1_state(
    config: Bot1Config,
    store: JsonFileStateStore,
    *,
    retention_days: Optional[int] = None,
    dry_run: bool = False,
    check_orphan_pending: bool = True,
) -> PruneStats:
    """Remove stale cleaned syncs, orphan pending PRs, and old delivery records."""
    days = retention_days if retention_days is not None else config.state_prune_retention_days
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    stats = PruneStats()

    pending_keys: set[str] = set()
    if check_orphan_pending:
        pending_list = store.list_pending_prs()
        if pending_list:
            pending_keys, stats.orphan_pending_reasons = _select_orphan_pending(
                pending_list,
                config,
            )

    if dry_run:
        cleaned, deliveries, pending = store.preview_retention_prune(
            cutoff=cutoff,
            pending_keys=pending_keys,
        )
        stats.removed_cleaned_syncs = cleaned
        stats.removed_deliveries = deliveries
        stats.removed_orphan_pending = pending
        return stats

    cleaned, deliveries, pending = store.retention_prune(
        cutoff=cutoff,
        pending_keys=pending_keys,
    )
    stats.removed_cleaned_syncs = cleaned
    stats.removed_deliveries = deliveries
    stats.removed_orphan_pending = pending

    if stats.any_removed:
        log(
            "bot1",
            "state pruned "
            f"cleaned_syncs={stats.removed_cleaned_syncs} "
            f"orphan_pending={stats.removed_orphan_pending} "
            f"deliveries={stats.removed_deliveries} "
            f"retention_days={days}",
        )

    return stats
