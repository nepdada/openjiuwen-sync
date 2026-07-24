"""Polling loop for GitCode mirror CI results."""

from __future__ import annotations

import json
import time
from typing import Callable, Optional

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from shared.logging.console import log


class Poller:
    def __init__(
        self,
        config: Bot2Config,
        store: StateStore,
        *,
        processor_factory: Optional[Callable[[], CIResultProcessor]] = None,
    ) -> None:
        self._config = config
        self._store = store
        self._processor_factory = processor_factory or (
            lambda: CIResultProcessor(config, store)
        )

    def run_forever(self) -> None:
        bot1_state = self._config.bot1_state_file
        if bot1_state is not None:
            exists = bot1_state.is_file()
            log(
                "bot2",
                f"bot1 state file: {bot1_state} exists={exists}",
            )
            if not exists:
                log(
                    "bot2",
                    "BOT1_STATE_FILE is set but file is missing — "
                    "mount PVC bot1-data at /data/bot1 in bot2 deployment",
                )
        else:
            log(
                "bot2",
                "BOT1_STATE_FILE not configured",
            )
        bot4_state = self._config.bot4_state_file
        if bot4_state is not None:
            exists = bot4_state.is_file()
            log(
                "bot2",
                f"bot4 state file: {bot4_state} exists={exists}",
            )
            if not exists:
                log(
                    "bot2",
                    "BOT4_STATE_FILE is set but file is missing — "
                    "mount PVC bot4-data at /data/bot4 in bot2 deployment",
                )
        else:
            log(
                "bot2",
                "BOT4_STATE_FILE not configured",
            )
        if bot1_state is None and bot4_state is None:
            log(
                "bot2",
                "neither BOT1_STATE_FILE nor BOT4_STATE_FILE configured — "
                "will fallback to filtered open PR scan",
            )
        log("bot2", f"poller started interval={self._config.poll_interval_seconds}s")
        while True:
            self.run_once()
            time.sleep(self._config.poll_interval_seconds)

    def run_once(self) -> None:
        with self._processor_factory() as processor:
            outcomes = processor.run_once()
        for outcome in outcomes:
            log("bot2", f"audit {json.dumps(outcome.to_audit_dict(), ensure_ascii=False)}")
