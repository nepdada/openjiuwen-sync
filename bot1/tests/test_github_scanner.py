"""Tests for GitHub PR discovery scanner."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from bot1_pr_mirror.github_scanner import GitHubPRScanner
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import parse_pull_request_event
from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.state import JsonFileStateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget

from bot1_pr_mirror.config import Bot1Config


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path) -> Bot1Config:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    return Bot1Config(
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


def _api_pr_from_fixture(name: str) -> dict:
    payload = json.loads((FIXTURES / name).read_text())
    pr = payload["pull_request"]
    pr.setdefault("state", "open")
    return pr


def test_scanner_enqueues_new_open_pr(tmp_path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    api_pr = _api_pr_from_fixture("pull_request_opened.json")

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.list_open_pull_requests.return_value = [api_pr]

    scanner = GitHubPRScanner(config, client_factory=lambda _token: mock_client)
    outcomes = scanner.discover(store, handler)

    assert len(outcomes) == 1
    assert outcomes[0].status == "discovered"
    assert outcomes[0].reason == "queued"
    pending = store.list_pending_prs()
    assert len(pending) == 1
    assert pending[0].github_pr == 123


def test_scanner_skips_already_synced_head_sha(tmp_path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    event = parse_pull_request_event(
        json.loads((FIXTURES / "pull_request_opened.json").read_text())
    )
    assert event is not None
    store.upsert_sync(
        MirrorSyncRecord(
            state_key=event.state_key,
            github_pr=event.github_pr,
            github_repo=event.github_repo,
            mirror_branch="github-pr-123",
            base_branch=event.base_branch,
            gitcode_owner="gc-org",
            gitcode_repo="demo-mirror",
            last_head_sha=event.head_sha,
            status="active",
        )
    )

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.list_open_pull_requests.return_value = [_api_pr_from_fixture("pull_request_opened.json")]

    with patch.object(PREventHandler, "enqueue_sync", wraps=handler.enqueue_sync) as mock_enqueue:
        scanner = GitHubPRScanner(config, client_factory=lambda _token: mock_client)
        outcomes = scanner.discover(store, handler)

    assert outcomes == []
    mock_enqueue.assert_not_called()


def test_scanner_triggers_cleanup_when_pr_no_longer_open(tmp_path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    opened = parse_pull_request_event(
        json.loads((FIXTURES / "pull_request_opened.json").read_text())
    )
    assert opened is not None

    with patch("bot1_pr_mirror.handler.GitHubPRGate") as mock_gate:
        mock_gate.return_value.__enter__.return_value.is_ready_for_mirror.return_value = {
            "ready": True,
            "reason": "ready",
        }
        with PREventHandler(config, store, gitcode_client=MagicMock()) as h:
            h.enqueue_sync(opened)
            h.execute_sync(opened)

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    mock_client.list_open_pull_requests.return_value = []
    closed_payload = json.loads((FIXTURES / "pull_request_closed.json").read_text())
    mock_client.get_pull_request.return_value = closed_payload["pull_request"]

    scanner = GitHubPRScanner(config, client_factory=lambda _token: mock_client)
    with PREventHandler(config, store, gitcode_client=MagicMock()) as handler:
        outcomes = scanner.discover(store, handler)

    assert any(item.reason == "cleaned" for item in outcomes)
    record = store.get_sync(opened.state_key)
    assert record is not None
    assert record.status == "cleaned"
