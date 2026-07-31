"""Discover merged GitCode MRs via REST API (replaces webhook)."""

from __future__ import annotations

from typing import Callable, Optional

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.models.events import is_pull_merged_within, merge_event_from_pull
from bot0_gitcode_sync.models.result import SyncResult
from bot0_gitcode_sync.repo_queue import run_repo_merge
from bot0_gitcode_sync.state import StateStore
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log


class GitCodeMergeScanner:
    def __init__(
        self,
        config: Bot0Config,
        *,
        client_factory: Optional[Callable[[MirrorTarget], GitCode]] = None,
    ) -> None:
        self._config = config
        self._client_factory = client_factory

    def _client(self, target: MirrorTarget) -> GitCode:
        if self._client_factory is not None:
            return self._client_factory(target)
        return GitCode(
            api_key=self._config.gitcode_token,
            owner=target.gitcode_owner,
            repo=target.gitcode_repo,
        )

    def scan(self, handler: MergeEventHandler, store: StateStore) -> list[SyncResult]:
        targets = self._config.mirror_map.unique_gitcode_targets()
        if not targets:
            log(
                "bot0",
                "gitcode scan skipped: BOT_MIRROR_MAP has no gitcode targets",
            )
            return []

        results: list[SyncResult] = []
        for target in targets:
            results.extend(self._scan_target(target, handler, store))
        return results

    def _scan_target(
        self,
        target: MirrorTarget,
        handler: MergeEventHandler,
        store: StateStore,
    ) -> list[SyncResult]:
        results: list[SyncResult] = []
        client = self._client(target)
        try:
            pulls = client.pulls.list(
                owner=target.gitcode_owner,
                repo=target.gitcode_repo,
                state="merged",
                per_page=self._config.poll_merged_limit,
            )
        except GitCodeAPIError as exc:
            log(
                "bot0",
                f"gitcode scan failed for {target.full_name}: {exc}",
            )
            return results
        finally:
            if self._client_factory is None:
                client.close()

        if not isinstance(pulls, list):
            return results

        log("bot0", f"gitcode scan {target.full_name}: {len(pulls)} merged MR(s)")

        for pull in pulls:
            if not is_pull_merged_within(
                pull,
                max_age_seconds=self._config.poll_merged_max_age_seconds,
            ):
                log(
                    "bot0",
                    f"gitcode scan skip stale merged MR in {target.full_name} "
                    f"(max_age={self._config.poll_merged_max_age_seconds}s)",
                )
                continue
            try:
                event = merge_event_from_pull(
                    pull,
                    gitcode_owner=target.gitcode_owner,
                    gitcode_repo=target.gitcode_repo,
                )
            except ValueError as exc:
                log("bot0", f"gitcode scan skip malformed MR in {target.full_name}: {exc}")
                continue
            if event is None:
                continue
            if store.is_processed(event.dedup_key):
                continue
            results.append(
                run_repo_merge(
                    event.gitcode_repo_full,
                    lambda event=event: handler.handle(event),
                ),
            )
        return results
