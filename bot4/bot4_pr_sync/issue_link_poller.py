"""Background poller that periodically reconciles issue links for known PR mappings.

Bot4's webhook flow does not reconcile issue links at all — that only happens
here. Since issue-link edits can happen on either GitHub or GitCode without
touching the PR/MR itself, this poller sweeps all known mappings on an interval
and reconciles each one under the same per-MR ``mr_queue`` lane used by
webhook handling, so a reconcile can never race a concurrent webhook update.
"""

from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path
from typing import Any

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
        """Start the background poll loop as a daemon thread, unless disabled."""
        if not self._enabled():
            log(
                "bot4",
                "issue-link poller disabled (BOT4_ENABLE_ISSUE_LINK_SYNC=false or "
                "BOT3_STATE_FILE not found); no-op",
            )
            return
        interval = getattr(self._config, "issue_link_poll_seconds", 60)
        self._thread = threading.Thread(
            target=self._run,
            name="bot4-issue-link-poller",
            daemon=True,
        )
        self._thread.start()
        log("bot4", f"issue-link poller started interval={interval}s")

    def _run(self) -> None:
        interval = getattr(self._config, "issue_link_poll_seconds", 60)
        while True:
            try:
                self.poll_once()
            except Exception:
                log("bot4", f"issue-link poller cycle failed\n{traceback.format_exc()}")
            time.sleep(interval)

    def poll_once(self) -> int:
        """Reconcile every known mapping once, serialized per MR. Returns count run."""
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
        count = 0
        for mapping in list(self._store.iter_active_mappings()):
            gitcode_repo = mapping.gitcode_repo
            gitcode_mr = mapping.gitcode_mr
            key = mapping_key(gitcode_repo, gitcode_mr)
            self._mr_queue.run(
                key,
                lambda repo=gitcode_repo, mr=gitcode_mr: self._reconcile_current(repo, mr),
            )
            count += 1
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
        if not current.is_active:
            log(
                "bot4",
                f"issue-link poller: mapping for {gitcode_repo}!{gitcode_mr} "
                "already tombstoned; skipping",
            )
            return
        self._reconciler.reconcile(current)
