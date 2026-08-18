"""Discover open/closed GitHub PRs via REST API (replaces webhook enqueue)."""

from __future__ import annotations

from typing import Callable, Optional

import httpx

from bot1_pr_mirror.bot0_export_filter import is_bot0_export_event
from bot1_pr_mirror.bot4_sync_filter import is_bot4_sync_event
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_retry import github_token_for_repo
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import pull_request_event_from_api
from bot1_pr_mirror.models.state import MirrorSyncRecord, ProcessResult
from bot1_pr_mirror.poll_outcome import PendingPollOutcome
from bot1_pr_mirror.state.base import StateStore
from shared.logging.console import log
from shared.utils.sha import normalize_sha

_TRANSIENT_GITHUB_STATUS = frozenset({429, 500, 502, 503, 504})


class GitHubPRScanner:
    def __init__(
        self,
        config: Bot1Config,
        *,
        client_factory: Optional[Callable[[str], GitHubPRClient]] = None,
    ) -> None:
        self._config = config
        self._client_factory = client_factory or (lambda token: GitHubPRClient(token))

    def discover(
        self,
        store: StateStore,
        handler: PREventHandler,
    ) -> list[PendingPollOutcome]:
        repos = self._config.mirror_map.mapped_github_repos()
        if not repos:
            log(
                "bot1",
                "github scan skipped: BOT_MIRROR_MAP has no github_org/repo entries "
                "(legacy GITCODE_OWNER-only mode requires explicit mappings for poll)",
            )
            return []

        outcomes: list[PendingPollOutcome] = []
        for github_repo in repos:
            outcomes.extend(self._scan_repo(github_repo, store, handler))
        return outcomes

    def _scan_repo(
        self,
        github_repo: str,
        store: StateStore,
        handler: PREventHandler,
    ) -> list[PendingPollOutcome]:
        if self._config.resolve_mirror(github_repo) is None:
            return []

        owner, repo = GitHubPRClient.split_repo(github_repo)
        token = github_token_for_repo(self._config, github_repo)
        outcomes: list[PendingPollOutcome] = []

        try:
            with self._client_factory(token) as client:
                open_prs = client.list_open_pull_requests(owner, repo)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in _TRANSIENT_GITHUB_STATUS:
                log("bot1", f"github scan transient error for {github_repo}: {exc}")
                return [
                    PendingPollOutcome(
                        state_key=github_repo,
                        github_pr=0,
                        status="waiting",
                        reason="github_scan_transient",
                    )
                ]
            raise

        open_numbers = {int(item["number"]) for item in open_prs if item.get("number") is not None}
        log("bot1", f"github scan {github_repo}: {len(open_numbers)} open PR(s)")

        for raw in open_prs:
            try:
                event = pull_request_event_from_api(raw, action="synchronize")
            except ValueError as exc:
                log("bot1", f"github scan skip malformed PR in {github_repo}: {exc}")
                continue

            if not self._should_enqueue(event, store):
                continue

            if is_bot0_export_event(self._config, event):
                store.remove_pending_pr(event.state_key)
                log(
                    "bot1",
                    f"github scan skip bot0 export PR {event.state_key} "
                    f"(head={event.head_repo}:{event.head_ref})",
                )
                continue

            if is_bot4_sync_event(self._config, event):
                store.remove_pending_pr(event.state_key)
                log(
                    "bot1",
                    f"github scan skip bot4 sync PR {event.state_key} "
                    f"(head={event.head_repo}:{event.head_ref})",
                )
                continue

            action = "opened" if store.get_sync(event.state_key) is None else "synchronize"
            event = pull_request_event_from_api(raw, action=action)
            result = handler.enqueue_sync(event)
            outcomes.append(
                PendingPollOutcome(
                    state_key=event.state_key,
                    github_pr=event.github_pr,
                    status="discovered",
                    reason=result.reason,
                )
            )

        for record in store.list_active_syncs():
            if not self._config.mirror_map.same_github(record.github_repo, github_repo):
                continue
            if record.github_pr in open_numbers:
                continue
            outcome = self._cleanup_closed(record, store, handler, token)
            if outcome is not None:
                outcomes.append(outcome)

        return outcomes

    def cleanup_closed_active_syncs(
        self,
        store: StateStore,
        handler: PREventHandler,
        records: list[MirrorSyncRecord],
    ) -> list[PendingPollOutcome]:
        """Cleanup a batch of active syncs whose GitHub PR is closed/missing.

        Used by serve-mode poller (no full GitHub scan). Each record is checked
        individually via GET PR — unlike ``discover``, which uses the open-PR list.
        """
        outcomes: list[PendingPollOutcome] = []
        for record in records:
            if self._config.resolve_mirror(record.github_repo) is None:
                continue
            token = github_token_for_repo(self._config, record.github_repo)
            outcome = self._cleanup_closed(record, store, handler, token)
            if outcome is not None:
                outcomes.append(outcome)
        return outcomes

    @staticmethod
    def _should_enqueue(event, store: StateStore) -> bool:
        head = normalize_sha(event.head_sha)
        pending = store.get_pending_pr(event.state_key)
        if pending is not None and normalize_sha(pending.head_sha) == head:
            return True

        sync = store.get_sync(event.state_key)
        if (
            sync is not None
            and sync.status == "active"
            and normalize_sha(sync.last_head_sha or "") == head
        ):
            return False
        return True

    def _cleanup_closed(
        self,
        record: MirrorSyncRecord,
        store: StateStore,
        handler: PREventHandler,
        token: str,
    ) -> Optional[PendingPollOutcome]:
        owner, repo = GitHubPRClient.split_repo(record.github_repo)
        try:
            with self._client_factory(token) as client:
                raw = client.get_pull_request(owner, repo, record.github_pr)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raw = None
            elif exc.response.status_code in _TRANSIENT_GITHUB_STATUS:
                log(
                    "bot1",
                    f"github cleanup check transient error for {record.state_key}: {exc}",
                )
                return PendingPollOutcome(
                    state_key=record.state_key,
                    github_pr=record.github_pr,
                    status="waiting",
                    reason="github_cleanup_transient",
                )
            else:
                raise

        if raw is not None and str(raw.get("state") or "").lower() == "open":
            return None

        if raw is not None:
            event = pull_request_event_from_api(
                raw,
                action="closed",
                repository={"full_name": record.github_repo},
            )
        else:
            from bot1_pr_mirror.models.events import PullRequestEvent

            event = PullRequestEvent(
                action="closed",
                delivery_id="",
                github_pr=record.github_pr,
                head_repo=record.github_repo,
                head_ref=record.base_branch,
                head_sha=record.last_head_sha or "",
                base_repo=record.github_repo,
                base_ref=record.base_branch,
                base_sha=record.last_base_sha or "",
                merged=False,
                pr_title="",
                pr_url="",
                github_user="",
            )

        result: ProcessResult = handler.handle(event)
        log("bot1", f"github cleanup {record.state_key} ({result.reason})")
        return PendingPollOutcome(
            state_key=record.state_key,
            github_pr=record.github_pr,
            status="cleaned" if result.reason == "cleaned" else "skipped",
            reason=result.reason,
        )
