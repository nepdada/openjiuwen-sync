"""Poll GitCode for merged MRs and sync to GitHub."""

from __future__ import annotations

import time
import traceback
from typing import Callable, Optional

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.gitcode_scanner import GitCodeMergeScanner
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.models.result import SyncResult
from bot0_gitcode_sync.state import StateStore, get_state_store
from bot0_gitcode_sync.state_prune import prune_bot0_state
from shared.logging.console import log


class MergeSyncPoller:
    def __init__(
        self,
        config: Bot0Config,
        *,
        store_factory: Optional[Callable[[], StateStore]] = None,
        handler_factory: Optional[Callable[[], MergeEventHandler]] = None,
        scanner: Optional[GitCodeMergeScanner] = None,
    ) -> None:
        self._config = config
        self._store_factory = store_factory or (
            lambda: get_state_store(config.state_file, mirror_map=config.mirror_map)
        )
        self._handler_factory = handler_factory or (
            lambda: MergeEventHandler(config, self._store_factory())
        )
        self._scanner = scanner if scanner is not None else GitCodeMergeScanner(config)

    def run_forever(self) -> None:
        interval = self._config.poll_interval_seconds
        log("bot0", f"poll loop started interval={interval}s (gitcode merged MR scan)")
        while True:
            try:
                outcomes = self.run_once()
                for outcome in outcomes:
                    log(
                        "bot0",
                        f"poll {outcome.reason} {outcome.gitcode_repo} "
                        f"mr={outcome.merge_request_id} skipped={outcome.skipped}",
                    )
            except Exception:
                log("bot0", f"poll cycle failed\n{traceback.format_exc()}")
            time.sleep(interval)

    def run_once(self) -> list[SyncResult]:
        store = self._store_factory()
        prune_bot0_state(store, retention_days=self._config.state_prune_retention_days)
        with self._handler_factory() as handler:
            return self._scanner.scan(handler, store)
