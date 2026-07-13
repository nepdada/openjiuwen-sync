"""Tests for Bot 0 export PR filtering in Bot 1."""

from __future__ import annotations

import json
from pathlib import Path

from bot1_pr_mirror.bot0_export_filter import (
    is_bot0_export_event,
    is_bot0_export_pending,
    is_probable_bot0_export_pr,
    purge_bot0_export_pending,
)
from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.github_scanner import GitHubPRScanner
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import parse_pull_request_event
from bot1_pr_mirror.models.state import PendingPR
from bot1_pr_mirror.state import JsonFileStateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.github_native_export import NATIVE_EXPORT_PR_MARKER

FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path, **overrides: object) -> Bot1Config:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    defaults = dict(
        github_token="gh-test",
        gitcode_token="gc-test",
        gitcode_branch_token="gc-test",
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=target),
        github_clone_url_template="https://example.com/{owner}/{repo}.git",
        gitcode_push_url_template="https://gitcode.example/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        codearts_test_env="ci",
        trigger_codearts_ci=False,
        gitcode_testers=("ci-bot",),
        listen_host="127.0.0.1",
        listen_port=8080,
        webhook_secret="",
        skip_git_sync=True,
        pending_poll_interval_seconds=60,
        pending_retry_interval_seconds=120,
        state_prune_retention_days=5,
        github_poll_tokens=("gh-test",),
        github_api_timeout_seconds=60.0,
        github_api_retry_attempts=3,
    )
    defaults.update(overrides)
    return Bot1Config(**defaults)


def test_is_probable_bot0_export_pr_by_branch_prefix() -> None:
    assert is_probable_bot0_export_pr(head_ref="gitcode-mr-46-42cef48")
    assert not is_probable_bot0_export_pr(head_ref="alice-feature")


def test_is_probable_bot0_export_pr_by_body_marker() -> None:
    assert is_probable_bot0_export_pr(
        head_ref="feature/foo",
        pr_body=f"{NATIVE_EXPORT_PR_MARKER}\n\nhello",
    )


def test_regular_fork_pr_is_not_bot0_export() -> None:
    payload = json.loads((FIXTURES / "pull_request_opened_fork.json").read_text())
    event = parse_pull_request_event(payload)
    assert event is not None
    assert event.is_fork_pr is True
    assert not is_probable_bot0_export_pr(
        head_ref=event.head_ref,
        pr_body=event.pr_body,
    )


def test_handler_skips_bot0_export_and_removes_pending(tmp_path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)

    payload = json.loads((FIXTURES / "pull_request_bot0_export.json").read_text())
    event = parse_pull_request_event(payload)
    assert event is not None

    store.add_pending_pr(
        PendingPR(
            state_key=event.state_key,
            github_repo=event.github_repo,
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=event.head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=event.base_sha,
            pr_title=event.pr_title,
            pr_url=event.pr_url,
            pr_body=event.pr_body,
            github_user=event.github_user,
            last_action="opened",
            queued_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
    )

    result = handler.enqueue_sync(event)

    assert result.skipped is True
    assert result.reason == "bot0_export_pr"
    assert store.list_pending_prs() == []


def test_scanner_skips_bot0_export_pr(tmp_path) -> None:
    from unittest.mock import MagicMock

    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    api_pr = json.loads((FIXTURES / "pull_request_bot0_export.json").read_text())["pull_request"]
    api_pr.setdefault("state", "open")

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.list_open_pull_requests.return_value = [api_pr]

    scanner = GitHubPRScanner(config, client_factory=lambda _token: mock_client)
    outcomes = scanner.discover(store, handler)

    assert outcomes == []
    assert store.list_pending_prs() == []


def test_handler_skips_bot0_export_cleanup(tmp_path) -> None:
    from unittest.mock import MagicMock

    config = _config(tmp_path, skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    handler._git_sync = MagicMock()

    payload = json.loads((FIXTURES / "pull_request_bot0_export.json").read_text())
    payload["action"] = "closed"
    payload["pull_request"]["state"] = "closed"
    event = parse_pull_request_event(payload)
    assert event is not None

    result = handler.handle(event)

    assert result.skipped is True
    assert result.reason == "bot0_export_pr"
    handler._git_sync.delete_mirror_branch.assert_not_called()


def test_purge_bot0_export_pending(tmp_path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    payload = json.loads((FIXTURES / "pull_request_bot0_export.json").read_text())
    event = parse_pull_request_event(payload)
    assert event is not None

    store.add_pending_pr(
        PendingPR(
            state_key=event.state_key,
            github_repo=event.github_repo,
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=event.head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=event.base_sha,
            pr_title=event.pr_title,
            pr_url=event.pr_url,
            pr_body=event.pr_body,
            github_user=event.github_user,
            last_action="opened",
            queued_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
    )
    assert is_bot0_export_event(config, event)
    assert is_bot0_export_pending(config, store.list_pending_prs()[0])

    removed = purge_bot0_export_pending(config, store)

    assert removed == 1
    assert store.list_pending_prs() == []
