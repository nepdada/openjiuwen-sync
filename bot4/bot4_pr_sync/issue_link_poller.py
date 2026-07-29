"""Background poller that periodically reconciles issue links for known PR mappings.

Bot4's webhook flow does not reconcile issue links at all — that only happens
here. Since issue-link edits can happen on either GitHub or GitCode without
touching the PR/MR itself, this poller sweeps known mappings on an interval
(round-robin batches) and reconciles each one under the same per-MR
``mr_queue`` lane used by webhook handling, so a reconcile can never race a
concurrent webhook update.
"""

from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path
from typing import Any

from bot4_pr_sync.issue_link_io import is_gitcode_rate_limited
from bot4_pr_sync.mirror import is_mapped_gitcode_repo
from bot4_pr_sync.state import StateStore, mapping_key
from shared.logging.console import log

__all__ = ["IssueLinkPoller"]


class IssueLinkPoller:
    def __init__(
        self,
        config: Any,
        store: StateStore,
        reconciler: Any,
        mr_queue: Any,
    ) -> None:
        self._config = config
        self._store = store
        self._reconciler = reconciler
        self._mr_queue = mr_queue
        self._thread: threading.Thread | None = None
        self._reconcile_cursor = 0
        self._reconcile_backoff_until = 0.0

    def _bot3_state_file_ready(self) -> bool:
        bot3_path = getattr(self._config, "bot3_state_file", None)
        if bot3_path is None:
            return False
        return Path(bot3_path).is_file()

    def _enabled(self) -> bool:
        if not getattr(self._config, "enable_issue_link_sync", False):
            return False
        if not self._bot3_state_file_ready():
            return False
        return True

    def start(self) -> None:
        """Start the background poll loop as a daemon thread."""
        interval = getattr(self._config, "issue_link_poll_seconds", 600)
        batch = getattr(self._config, "issue_link_reconcile_batch_size", 20)
        self._thread = threading.Thread(
            target=self._run,
            name="bot4-issue-link-poller",
            daemon=True,
        )
        self._thread.start()
        if self._enabled():
            log(
                "bot4",
                f"issue-link poller started interval={interval}s batch={batch}",
            )
        else:
            log(
                "bot4",
                "issue-link reconcile disabled; poller still runs merge-tombstone prune "
                f"interval={interval}s",
            )

    def _run(self) -> None:
        interval = max(1, int(getattr(self._config, "issue_link_poll_seconds", 600)))
        while True:
            try:
                self._prune_merge_tombstones()
                self.poll_once()
            except Exception:
                log("bot4", f"issue-link poller cycle failed\n{traceback.format_exc()}")
            now = time.time()
            sleep_for = float(interval)
            if now < self._reconcile_backoff_until:
                sleep_for = max(sleep_for, self._reconcile_backoff_until - now)
            time.sleep(sleep_for)

    def _prune_merge_tombstones(self) -> None:
        retention = int(getattr(self._config, "merge_tombstone_retention_days", 90))
        max_entries = int(getattr(self._config, "merge_tombstone_max_entries", 10000))
        stats = self._store.prune_merge_tombstones(
            retention_days=retention,
            max_entries=max_entries,
        )
        if stats.any_removed:
            log(
                "bot4",
                "merge tombstones pruned "
                f"by_age={stats.removed_by_age} by_cap={stats.removed_by_cap} "
                f"protected_pending={stats.protected_pending} "
                f"remaining_merged={stats.remaining_merged}",
            )

    def poll_once(self) -> int:
        """Reconcile up to ``batch_size`` active mappings (round-robin).

        Returns the number of mappings attempted this cycle.
        """
        if not self._enabled():
            if not getattr(self._config, "enable_issue_link_sync", False):
                log(
                    "bot4",
                    "issue-link poller: BOT4_ENABLE_ISSUE_LINK_SYNC=false; skipping poll cycle",
                )
            elif not self._bot3_state_file_ready():
                log(
                    "bot4",
                    "issue-link poller: BOT3_STATE_FILE missing or not found; skipping poll cycle",
                )
            return 0

        now = time.time()
        if now < self._reconcile_backoff_until:
            return 0

        mappings = sorted(
            (
                item
                for item in self._store.iter_active_mappings()
                if is_mapped_gitcode_repo(self._config.mirror_map, item.gitcode_repo)
            ),
            key=lambda item: mapping_key(item.gitcode_repo, item.gitcode_mr),
        )
        if not mappings:
            return 0

        batch_size = max(1, int(getattr(self._config, "issue_link_reconcile_batch_size", 20)))
        total = len(mappings)
        start = self._reconcile_cursor % total
        selected = [
            mappings[(start + offset) % total] for offset in range(min(batch_size, total))
        ]

        count = 0
        for mapping in selected:
            gitcode_repo = mapping.gitcode_repo
            gitcode_mr = mapping.gitcode_mr
            key = mapping_key(gitcode_repo, gitcode_mr)
            try:
                self._mr_queue.run(
                    key,
                    lambda repo=gitcode_repo, mr=gitcode_mr: self._reconcile_current(
                        repo, mr
                    ),
                )
            except Exception as exc:
                if is_gitcode_rate_limited(exc):
                    backoff = max(
                        1,
                        int(
                            getattr(
                                self._config,
                                "issue_link_reconcile_429_backoff_seconds",
                                3600,
                            )
                        ),
                    )
                    self._reconcile_backoff_until = now + backoff
                    log(
                        "bot4",
                        f"issue-link reconcile rate-limited on {key}; "
                        f"backing off {backoff}s",
                    )
                    count += 1
                    break
                log(
                    "bot4",
                    f"issue-link reconcile warning for {key}: {exc}",
                )
            count += 1

        self._reconcile_cursor = (start + count) % total
        return count

    def _reconcile_current(self, gitcode_repo: str, gitcode_mr: int) -> None:
        """Re-fetch the mapping under the MR lane before reconciling.

        ``poll_once`` snapshots mappings before queueing work; by the time this
        runs, a concurrent webhook-triggered close/cleanup on the same lane may
        have already removed or tombstoned the mapping. Reconciling (and
        upserting) a stale active snapshot would resurrect work that should
        stop, so we re-check against the store first.
        """
        current = self._store.get_mapping(gitcode_repo, gitcode_mr)
        if current is None:
            log(
                "bot4",
                f"issue-link poller: mapping for {gitcode_repo}!{gitcode_mr} "
                "removed before reconcile ran; skipping",
            )
            return
        if not is_mapped_gitcode_repo(self._config.mirror_map, current.gitcode_repo):
            log(
                "bot4",
                f"issue-link poller: mapping for {gitcode_repo}!{gitcode_mr} "
                "outside BOT_MIRROR_MAP; skipping",
            )
            return
        if not current.is_active:
            log(
                "bot4",
                f"issue-link poller: mapping for {gitcode_repo}!{gitcode_mr} "
                "already tombstoned; skipping",
            )
            return
        self._reconciler.reconcile(current)
