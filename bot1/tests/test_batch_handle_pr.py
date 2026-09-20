"""Tests for the Bot1 backlog/reconcile batch runner."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot1_pr_mirror.batch_handle_pr import _process_one
from bot1_pr_mirror.models.state import ProcessResult
from bot1_pr_mirror.poll_outcome import PendingPollOutcome


def _pull_payload() -> dict:
    return {
        "number": 808,
        "state": "open",
        "title": "updated pull",
        "body": "body",
        "html_url": "https://github.com/acme/demo/pull/808",
        "user": {"login": "alice"},
        "head": {
            "sha": "b" * 40,
            "ref": "feature",
            "repo": {"full_name": "alice/demo"},
        },
        "base": {
            "sha": "a" * 40,
            "ref": "main",
            "repo": {"full_name": "acme/demo"},
        },
    }


def test_process_one_rechecks_active_pr_and_reports_poll_failure() -> None:
    config = SimpleNamespace(
        state_file="state.json",
        mirror_map=MagicMock(),
        github_api_timeout_seconds=10.0,
    )
    handler = MagicMock()
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.enqueue_sync.return_value = ProcessResult(
        action="synchronize",
        state_key="acme/demo#808",
        skipped=False,
        reason="queued",
        head_sha="b" * 40,
        mirror_branch="github-pr-808",
    )
    poller = MagicMock()
    poller.process_state_key.return_value = PendingPollOutcome(
        state_key="acme/demo#808",
        github_pr=808,
        status="waiting",
        reason="mirror_sync_error",
    )

    with patch("bot1_pr_mirror.batch_handle_pr.JsonFileStateStore"), patch(
        "bot1_pr_mirror.batch_handle_pr.call_github_with_retry",
        return_value=_pull_payload(),
    ), patch(
        "bot1_pr_mirror.batch_handle_pr.PREventHandler",
        return_value=handler,
    ), patch(
        "bot1_pr_mirror.batch_handle_pr.PendingMirrorPoller",
        return_value=poller,
    ):
        outcome = _process_one(config, "acme/demo", 808, "synchronize")

    handler.enqueue_sync.assert_called_once()
    poller.process_state_key.assert_called_once_with("acme/demo#808")
    assert outcome.status == "waiting"
    assert outcome.detail == "mirror_sync_error"
