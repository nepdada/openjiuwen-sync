"""Terminal skip gates for targeted sync vs comment mutations."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _config(tmp_path: Path) -> Bot2Config:
    target = MirrorTarget(gitcode_owner="org", gitcode_repo="mirror")
    return Bot2Config(
        github_token="gh",
        gitcode_token="gc",
        gitcode_branch_token="gc",
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=target),
        state_file=tmp_path / "state.json",
        poll_interval_seconds=60,
        writeback_retry_attempts=1,
        pending_max_attempts=10,
        enable_check_run=False,
        enable_cleanup=False,
        bot1_state_file=None,
        bot3_state_file=None,
        bot4_state_file=None,
        listen_host="127.0.0.1",
        listen_port=8081,
        webhook_secret="",
        enable_github_comment_sync=True,
    )


def test_skip_terminal_full_sync_blocks_inactive_but_mutation_allows(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    key = StateStore.gitcode_pr_key("org", "mirror", 42)
    store.mark_inactive_skip(key, reason="merged", skipped_at="2026-07-29T00:00:00Z")

    with CIResultProcessor(config, store, github_client=MagicMock()) as processor:
        assert (
            processor._skip_terminal_pr(key, context="targeted", skip_inactive=True)  # noqa: SLF001
            is True
        )
        assert (
            processor._skip_terminal_pr(  # noqa: SLF001
                key, context="mutation", skip_inactive=False
            )
            is False
        )


def test_skip_terminal_blocks_cleaned_even_for_mutations(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    key = StateStore.gitcode_pr_key("org", "mirror", 43)
    store.mark_cleaned_up(key, cleaned_up_at="2026-07-29T00:00:00Z")

    with CIResultProcessor(config, store, github_client=MagicMock()) as processor:
        assert (
            processor._skip_terminal_pr(  # noqa: SLF001
                key, context="mutation", skip_inactive=False
            )
            is True
        )
