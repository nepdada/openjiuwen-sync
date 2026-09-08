"""Poll pending GitHub PRs and mirror when gate checks pass."""

from __future__ import annotations

import time
import traceback
from typing import Callable, Optional

import httpx

from bot1_pr_mirror.bot0_export_filter import purge_bot0_export_pending
from bot1_pr_mirror.bot4_sync_filter import purge_bot4_sync_pending
from bot1_pr_mirror.branch_repo import is_gitcode_rate_limited
from bot1_pr_mirror.cla_guidance import build_cla_guidance_comment
from bot1_pr_mirror.cla_recheck import pending_age_seconds, request_cla_assistant_recheck
from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_pr_gate import GitHubPRGate
from bot1_pr_mirror.github_retry import call_github_with_retry
from bot1_pr_mirror.github_scanner import GitHubPRScanner
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.lfs_guidance import (
    LFS_BLOCK_REASON,
    build_lfs_guidance_comment,
    is_lfs_objects_missing_error,
)
from bot1_pr_mirror.models.state import MirrorSyncRecord, PendingPR, ProcessResult
from bot1_pr_mirror.poll_outcome import PendingPollOutcome
from bot1_pr_mirror.state import JsonFileStateStore
from bot1_pr_mirror.state.base import StateStore
from bot1_pr_mirror.state_prune import prune_bot1_state
from shared.logging.console import log
from shared.utils.sha import normalize_sha

_split_github_repo = GitHubPRClient.split_repo
_MIRROR_DONE_REASONS = frozenset({"synced", "already_synced"})
_WAITING_REASONS = frozenset({
    "branch_repo_fork_rate_limited",
    "branch_repo_push_denied",
    "branch_repo_mr_create_denied",
    "mirror_branch_missing",
})
_TRANSIENT_GITHUB_STATUS = frozenset({429, 500, 502, 503, 504})


class PendingMirrorPoller:
    def __init__(
        self,
        config: Bot1Config,
        *,
        store_factory: Optional[Callable[[], StateStore]] = None,
        handler_factory: Optional[Callable[[], PREventHandler]] = None,
        scanner: Optional[GitHubPRScanner] = None,
        github_scan: bool = True,
    ) -> None:
        self._config = config
        self._github_scan = github_scan
        self._store_factory = store_factory or (
            lambda: JsonFileStateStore(config.state_file, mirror_map=config.mirror_map)
        )
        self._handler_factory = handler_factory or (
            lambda: PREventHandler(config, self._store_factory())
        )
        self._scanner = scanner if scanner is not None else GitHubPRScanner(config)
        self._issue_link_reconcile_cursor = 0
        self._issue_link_reconcile_last_at = 0.0
        self._issue_link_reconcile_backoff_until = 0.0
        self._active_sync_cleanup_cursor = 0
        self._active_sync_cleanup_last_at = 0.0

    def _loop_interval_seconds(self) -> int:
        if self._github_scan:
            return self._config.pending_poll_interval_seconds
        return self._config.pending_retry_interval_seconds

    def run_forever(self) -> None:
        interval = self._loop_interval_seconds()
        if self._github_scan:
            log("bot1", f"poll loop started interval={interval}s (github scan + pending queue)")
        else:
            log(
                "bot1",
                f"pending retry loop started interval={interval}s "
                f"(waiting PRs only; webhook triggers immediate gate)",
            )
        while True:
            try:
                outcomes = self.run_once(log_waiting=self._github_scan)
                for outcome in outcomes:
                    if not self._github_scan and outcome.status == "waiting":
                        continue
                    log(
                        "bot1",
                        f"pending poll {outcome.status} {outcome.state_key} ({outcome.reason})",
                    )
            except Exception:
                log("bot1", f"pending poller cycle failed\n{traceback.format_exc()}")
            time.sleep(interval)

    def process_state_key(self, state_key: str) -> Optional[PendingPollOutcome]:
        """Run gate + mirror for one queued PR (webhook immediate attempt)."""
        store = self._store_factory()
        pending = store.get_pending_pr(state_key)
        if pending is None:
            return None
        with self._handler_factory() as handler:
            outcome = self._process_pending(
                pending,
                store,
                handler,
                log_waiting=True,
                log_prefix="webhook",
            )
        if outcome.status != "waiting":
            log(
                "bot1",
                f"webhook gate {outcome.status} {outcome.state_key} ({outcome.reason})",
            )
        return outcome

    def run_once(self, *, log_waiting: bool = True) -> list[PendingPollOutcome]:
        store = self._store_factory()
        outcomes: list[PendingPollOutcome] = []

        purge_bot0_export_pending(self._config, store)
        purge_bot4_sync_pending(self._config, store)

        if self._github_scan:
            with self._handler_factory() as handler:
                outcomes.extend(self._scanner.discover(store, handler))

        # Process pending mirrors first so new PRs are not starved by
        # issue-link reconcile / maintenance over the full active set.
        pending_list = store.list_pending_prs()
        if pending_list:
            with self._handler_factory() as handler:
                for pending in pending_list:
                    outcomes.append(
                        self._process_pending(
                            pending,
                            store,
                            handler,
                            log_waiting=log_waiting,
                        )
                    )

        pending_after = store.list_pending_prs()
        # Use the pre-process pending snapshot so PRs that mirrored (and left
        # the queue) this cycle are not conflicted-label'd again; they already
        # ran `_sync_conflicted_label_safe` inside `_process_pending`.
        self._sync_conflicted_labels_for_synced_prs(store, pending_list)
        self._reconcile_issue_links_for_active_syncs(store, pending_after)
        # Serve mode has no GitHub open-PR scan; reclaim active syncs whose GH
        # PR closed so retention prune can age them out after cleanup.
        if not self._github_scan:
            outcomes.extend(self._cleanup_closed_active_syncs(store))

        if not pending_list and not outcomes:
            self._prune_state(store)
            return outcomes

        self._prune_state(store)
        return outcomes

    def _prune_state(self, store: StateStore) -> None:
        if not isinstance(store, JsonFileStateStore):
            return
        try:
            prune_bot1_state(
                self._config,
                store,
                check_orphan_pending=False,
            )
        except Exception:
            log("bot1", f"state prune failed\n{traceback.format_exc()}")

    def _sync_conflicted_label_safe(
        self,
        github_repo: str,
        github_pr: int,
        pr: dict,
    ) -> None:
        try:
            def _run(token: str) -> str:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    return client.sync_conflicted_label(github_repo, github_pr, pr)

            action = call_github_with_retry(
                self._config,
                _run,
                log_label=f"conflicted label {github_repo}#{github_pr}",
                github_repo=github_repo,
            )
            if action != "none":
                log(
                    "bot1",
                    f"conflicted label {action} on {github_repo}#{github_pr} "
                    f"(mergeable_state={pr.get('mergeable_state')})",
                )
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return
            log("bot1", f"conflicted label sync warning for {github_repo}#{github_pr}: {exc}")
        except httpx.RequestError as exc:
            log(
                "bot1",
                f"conflicted label sync request error for {github_repo}#{github_pr}: {exc}",
            )
        except Exception as exc:
            log("bot1", f"conflicted label sync warning for {github_repo}#{github_pr}: {exc}")

    def _sync_conflicted_labels_for_synced_prs(
        self,
        store: StateStore,
        pending_list: list[PendingPR],
    ) -> None:
        pending_keys = {item.state_key for item in pending_list}
        active_records = [
            record
            for record in store.list_active_syncs()
            if record.state_key not in pending_keys
            and self._config.resolve_mirror(record.github_repo) is not None
        ]
        if not active_records:
            return

        for record in active_records:
            self._sync_conflicted_label_for_record(record)

    def _reconcile_issue_links_for_active_syncs(
        self,
        store: StateStore,
        pending_list: list[PendingPR],
    ) -> None:
        """Reconcile issue links on a slower cadence than the main pending poll.

        Main poll keeps processing new PRs; this path only runs when the
        reconcile interval elapses, processes at most ``batch_size`` active
        mirrors (round-robin), and backs off on GitCode 429.
        """
        now = time.time()
        if now < self._issue_link_reconcile_backoff_until:
            return
        interval = self._config.issue_link_reconcile_interval_seconds
        if interval > 0 and (now - self._issue_link_reconcile_last_at) < interval:
            return

        pending_keys = {item.state_key for item in pending_list}
        records = sorted(
            (
                record
                for record in store.list_active_syncs()
                if record.state_key not in pending_keys
                and record.gitcode_pr_number is not None
                and self._config.resolve_mirror(record.github_repo) is not None
            ),
            key=lambda item: item.state_key,
        )
        if not records:
            return

        batch_size = max(1, self._config.issue_link_reconcile_batch_size)
        total = len(records)
        start = self._issue_link_reconcile_cursor % total
        selected = [records[(start + offset) % total] for offset in range(min(batch_size, total))]

        self._issue_link_reconcile_last_at = now
        processed = 0
        with self._handler_factory() as handler:
            for record in selected:
                try:
                    handler.reconcile_issue_links(record)
                except Exception as exc:
                    if is_gitcode_rate_limited(exc):
                        backoff = max(
                            1,
                            self._config.issue_link_reconcile_429_backoff_seconds,
                        )
                        self._issue_link_reconcile_backoff_until = now + backoff
                        log(
                            "bot1",
                            f"issue-link reconcile rate-limited on {record.state_key}; "
                            f"backing off {backoff}s",
                        )
                        processed += 1
                        break
                    log(
                        "bot1",
                        f"issue-link reconcile warning for {record.state_key}: {exc}",
                    )
                processed += 1

        self._issue_link_reconcile_cursor = (start + processed) % total

    def _cleanup_closed_active_syncs(self, store: StateStore) -> list[PendingPollOutcome]:
        """Batch-cleanup active syncs whose GitHub PR is closed (serve mode).

        Converts orphans to ``cleaned`` via the normal close handler so retention
        prune can delete them after ``state_prune_retention_days``.
        """
        now = time.time()
        interval = self._config.active_sync_cleanup_interval_seconds
        if interval > 0 and (now - self._active_sync_cleanup_last_at) < interval:
            return []

        records = sorted(
            (
                record
                for record in store.list_active_syncs()
                if self._config.resolve_mirror(record.github_repo) is not None
            ),
            key=lambda item: item.state_key,
        )
        if not records:
            return []

        batch_size = max(1, self._config.active_sync_cleanup_batch_size)
        total = len(records)
        start = self._active_sync_cleanup_cursor % total
        selected = [records[(start + offset) % total] for offset in range(min(batch_size, total))]

        self._active_sync_cleanup_last_at = now
        with self._handler_factory() as handler:
            outcomes = self._scanner.cleanup_closed_active_syncs(store, handler, selected)

        self._active_sync_cleanup_cursor = (start + len(selected)) % total
        return outcomes

    def _sync_conflicted_label_for_record(
        self,
        record: MirrorSyncRecord,
    ) -> None:
        owner, repo = _split_github_repo(record.github_repo)
        try:
            def _run(token: str) -> tuple[str, dict]:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    pr = client.get_pull_request(owner, repo, record.github_pr)
                    if pr.get("state") != "open":
                        return "none", pr
                    action = client.sync_conflicted_label(
                        record.github_repo,
                        record.github_pr,
                        pr,
                    )
                    return action, pr

            action, pr = call_github_with_retry(
                self._config,
                _run,
                log_label=f"conflicted label {record.state_key}",
                github_repo=record.github_repo,
            )
            if action != "none":
                log(
                    "bot1",
                    f"conflicted label {action} on {record.state_key} "
                    f"(mergeable_state={pr.get('mergeable_state')})",
                )
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return
            log("bot1", f"conflicted label sync warning for {record.state_key}: {exc}")
        except httpx.RequestError as exc:
            log("bot1", f"conflicted label check request error for {record.state_key}: {exc}")
        except Exception as exc:
            log("bot1", f"conflicted label sync warning for {record.state_key}: {exc}")

    def _process_pending(
        self,
        pending: PendingPR,
        store: StateStore,
        handler: PREventHandler,
        *,
        log_waiting: bool = True,
        log_prefix: str = "pending",
    ) -> PendingPollOutcome:
        if self._config.resolve_mirror(pending.github_repo) is None:
            return PendingPollOutcome(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                status="skipped",
                reason="unmapped_github_repo",
            )

        owner, repo = _split_github_repo(pending.github_repo)
        try:
            def _run(token: str) -> tuple[dict, dict, bool, bool]:
                with GitHubPRGate(
                    owner,
                    repo,
                    pending.github_pr,
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                    skip_cla_check=self._config.skip_cla_check,
                ) as gate:
                    pr = gate.get_pr()
                    readiness = gate.is_ready_for_mirror(pr)
                    if self._config.skip_cla_check:
                        return pr, readiness, False, False
                    cla_unsuccessful = gate.has_unsuccessful_cla_status(pr)
                    cla_missing = gate.has_missing_cla_status(pr)
                    return pr, readiness, cla_unsuccessful, cla_missing

            pr, readiness, cla_unsuccessful, cla_missing = call_github_with_retry(
                self._config,
                _run,
                log_label=f"github gate {pending.state_key}",
                github_repo=pending.github_repo,
            )
            if pr.get("state") != "open":
                store.remove_pending_pr(pending.state_key)
                log("bot1", f"{log_prefix} {pending.state_key} removed: pr_not_open")
                return PendingPollOutcome(
                    state_key=pending.state_key,
                    github_pr=pending.github_pr,
                    status="removed",
                    reason="pr_not_open",
                )

            pending = self._refresh_pending_head_from_pr(pending, store, pr)
            if self._is_lfs_soft_blocked(pending):
                if log_waiting:
                    log(
                        "bot1",
                        f"{log_prefix} {pending.state_key} waiting: {LFS_BLOCK_REASON}",
                    )
                return PendingPollOutcome(
                    state_key=pending.state_key,
                    github_pr=pending.github_pr,
                    status="waiting",
                    reason=LFS_BLOCK_REASON,
                )

            self._sync_conflicted_label_safe(pending.github_repo, pending.github_pr, pr)
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if exc.response is not None else 0
            if status_code == 404:
                store.remove_pending_pr(pending.state_key)
                log("bot1", f"{log_prefix} {pending.state_key} removed: pr_not_found")
                return PendingPollOutcome(
                    state_key=pending.state_key,
                    github_pr=pending.github_pr,
                    status="removed",
                    reason="pr_not_found",
                )
            if status_code in _TRANSIENT_GITHUB_STATUS:
                log("bot1", f"{log_prefix} {pending.state_key} github api transient error: {exc}")
                return PendingPollOutcome(
                    state_key=pending.state_key,
                    github_pr=pending.github_pr,
                    status="waiting",
                    reason="github_api_transient",
                )
            raise
        except httpx.RequestError as exc:
            log("bot1", f"{log_prefix} {pending.state_key} github api request error: {exc}")
            return PendingPollOutcome(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                status="waiting",
                reason="github_api_transient",
            )

        if not readiness["ready"]:
            reason = str(readiness["reason"])
            self._maybe_request_cla_recheck(
                pending,
                store,
                pr=pr,
                cla_missing=cla_missing,
            )
            self._maybe_post_cla_guidance(
                pending,
                store,
                pr=pr,
                cla_unsuccessful=cla_unsuccessful,
            )
            if log_waiting:
                log("bot1", f"{log_prefix} {pending.state_key} waiting: {reason}")
            return PendingPollOutcome(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                status="waiting",
                reason=reason,
            )

        try:
            result = handler.execute_sync(pending.to_event())
        except Exception as exc:
            # Keep the PR queued and continue the pending cycle (e.g. Git LFS
            # push rejected must not abort mirroring of later PRs in this pass).
            if is_lfs_objects_missing_error(exc):
                self._handle_lfs_mirror_failure(
                    pending,
                    store,
                    pr=pr,
                    log_prefix=log_prefix,
                    exc=exc,
                )
                return PendingPollOutcome(
                    state_key=pending.state_key,
                    github_pr=pending.github_pr,
                    status="waiting",
                    reason=LFS_BLOCK_REASON,
                )
            log(
                "bot1",
                f"{log_prefix} {pending.state_key} mirror sync error "
                f"(left pending): {exc}",
            )
            return PendingPollOutcome(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                status="waiting",
                reason="mirror_sync_error",
            )

        if result.reason in _MIRROR_DONE_REASONS:
            store.remove_pending_pr(pending.state_key)
            return PendingPollOutcome(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                status="mirrored",
                reason=result.reason,
            )

        return self._outcome_from_result(pending, result)

    def _refresh_pending_head_from_pr(
        self,
        pending: PendingPR,
        store: StateStore,
        pr: dict,
    ) -> PendingPR:
        live_sha = normalize_sha(str((pr.get("head") or {}).get("sha") or ""))
        if not live_sha:
            return pending
        changed = False
        if live_sha != normalize_sha(pending.head_sha):
            pending.head_sha = live_sha
            changed = True
        if (
            pending.mirror_block_reason == LFS_BLOCK_REASON
            and pending.blocked_head_sha
            and normalize_sha(pending.blocked_head_sha) != live_sha
        ):
            pending.mirror_block_reason = ""
            pending.blocked_head_sha = ""
            changed = True
        if changed:
            store.add_pending_pr(pending)
        return pending

    @staticmethod
    def _is_lfs_soft_blocked(pending: PendingPR) -> bool:
        if pending.mirror_block_reason != LFS_BLOCK_REASON:
            return False
        if not pending.blocked_head_sha:
            return False
        return normalize_sha(pending.blocked_head_sha) == normalize_sha(pending.head_sha)

    def _handle_lfs_mirror_failure(
        self,
        pending: PendingPR,
        store: StateStore,
        *,
        pr: dict,
        log_prefix: str,
        exc: Exception,
    ) -> None:
        head_sha = normalize_sha(pending.head_sha) or normalize_sha(
            str((pr.get("head") or {}).get("sha") or "")
        )
        pending.mirror_block_reason = LFS_BLOCK_REASON
        pending.blocked_head_sha = head_sha
        log(
            "bot1",
            f"{log_prefix} {pending.state_key} mirror sync error "
            f"({LFS_BLOCK_REASON}, soft-blocked sha={head_sha[:7] or '?'}): {exc}",
        )
        self._maybe_post_lfs_guidance(pending, store, pr=pr)
        store.add_pending_pr(pending)

    def _maybe_post_lfs_guidance(
        self,
        pending: PendingPR,
        store: StateStore,
        *,
        pr: dict,
    ) -> None:
        if pending.lfs_warning_posted:
            return

        author = (pending.github_user or "").strip()
        if not author:
            author = str((pr.get("user") or {}).get("login") or "").strip()
        body = build_lfs_guidance_comment(author)

        try:
            def _run(token: str) -> dict:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    return client.create_issue_comment(
                        pending.github_repo,
                        pending.github_pr,
                        body=body,
                    )

            call_github_with_retry(
                self._config,
                _run,
                log_label=f"lfs guidance {pending.state_key}",
                github_repo=pending.github_repo,
            )
        except Exception as post_exc:
            log("bot1", f"lfs guidance comment warning for {pending.state_key}: {post_exc}")
            return

        pending.lfs_warning_posted = True
        if not pending.github_user and author:
            pending.github_user = author
        log("bot1", f"posted lfs guidance on {pending.state_key}")

    def _maybe_request_cla_recheck(
        self,
        pending: PendingPR,
        store: StateStore,
        *,
        pr: dict,
        cla_missing: bool,
    ) -> None:
        if not cla_missing:
            return
        head_sha = normalize_sha(pending.head_sha) or normalize_sha(
            str((pr.get("head") or {}).get("sha") or "")
        )
        if not head_sha:
            return
        if normalize_sha(pending.cla_recheck_head_sha) == head_sha:
            return
        age = pending_age_seconds(pr=pr, queued_at=pending.queued_at)
        if age is None or age < self._config.cla_recheck_after_seconds:
            return

        owner, repo = _split_github_repo(pending.github_repo)
        try:
            request_cla_assistant_recheck(
                owner,
                repo,
                pending.github_pr,
                timeout=self._config.github_api_timeout_seconds,
            )
        except Exception as exc:
            log("bot1", f"cla recheck warning for {pending.state_key}: {exc}")
            return

        pending.cla_recheck_head_sha = head_sha
        store.add_pending_pr(pending)
        log(
            "bot1",
            f"requested cla-assistant recheck for {pending.state_key} "
            f"(sha={head_sha[:7]}, age={int(age)}s)",
        )

    def _maybe_post_cla_guidance(
        self,
        pending: PendingPR,
        store: StateStore,
        *,
        pr: dict,
        cla_unsuccessful: bool,
    ) -> None:
        if pending.cla_guidance_posted or not cla_unsuccessful:
            return

        author = (pending.github_user or "").strip()
        if not author:
            author = str((pr.get("user") or {}).get("login") or "").strip()
        body = build_cla_guidance_comment(author)

        try:
            def _run(token: str) -> dict:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    return client.create_issue_comment(
                        pending.github_repo,
                        pending.github_pr,
                        body=body,
                    )

            call_github_with_retry(
                self._config,
                _run,
                log_label=f"cla guidance {pending.state_key}",
                github_repo=pending.github_repo,
            )
        except Exception as exc:
            log("bot1", f"cla guidance comment warning for {pending.state_key}: {exc}")
            return

        pending.cla_guidance_posted = True
        if not pending.github_user and author:
            pending.github_user = author
        store.add_pending_pr(pending)
        log("bot1", f"posted cla guidance on {pending.state_key}")

    @staticmethod
    def _outcome_from_result(pending: PendingPR, result: ProcessResult) -> PendingPollOutcome:
        if result.reason in _WAITING_REASONS:
            status = "waiting"
        elif result.skipped:
            status = "skipped"
        else:
            status = "failed"
        return PendingPollOutcome(
            state_key=pending.state_key,
            github_pr=pending.github_pr,
            status=status,
            reason=result.reason,
        )
