"""Tests for merge_event_from_pull and GitCode merge scanner."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.gitcode_scanner import GitCodeMergeScanner
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.models.events import merge_event_from_pull, parse_merge_event
from bot0_gitcode_sync.state.store import StateStore, SyncRecord
from shared.config import MirrorMap, MirrorTarget


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path, *, poll_merged_max_age_seconds: int = 0) -> Bot0Config:
    """Default max_age=0 disables age filter so fixture timestamps stay valid."""
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        }
    )
    return Bot0Config(
        github_token="gh-token",
        github_fork_token="gh-token",
        gitcode_token="gc-token",
        mirror_map=mirror,
        github_clone_url_template="https://github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://gitcode.com/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        force_push=True,
        push_retry_attempts=3,
        api_retry_attempts=3,
        listen_host="127.0.0.1",
        listen_port=8082,
        webhook_secret="",
        skip_git_sync=True,
        default_github_repo="",
        merged_label="merged",
        merge_github_pr=False,
        github_pr_merge_method="merge",
        poll_interval_seconds=60,
        poll_merged_limit=50,
        poll_merged_max_age_seconds=poll_merged_max_age_seconds,
        export_gitcode_native_pr=False,
        native_pr_branch_prefix="gitcode-mr-",
        native_pr_merge_method="merge",
        export_native_pr_non_fatal=True,
        native_pr_mirror_label="check-successful",
        delete_exported_branch_after_merge=True,
        comment_sync_enabled=False,
        comment_sync_worker_enabled=True,
        comment_sync_interval_seconds=60,
        comment_sync_batch_size=20,
        comment_sync_max_attempts=20,
        comment_sync_max_comments=10,
        comment_sync_include_bot_comments=True,
        comment_sync_skip_system_messages=True,
        comment_sync_transport_filters=True,
        comment_sync_marker="<!-- bot0-gitcode-comment-sync -->",
        comment_sync_mode="denylist",
        git_command_timeout_seconds=600.0,
        state_prune_retention_days=30,
        webhook_max_concurrent=10,
    )


def test_merge_event_from_pull_webhook_fixture_attrs() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    attrs = payload["object_attributes"]
    event = merge_event_from_pull(
        attrs,
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )
    assert event is not None
    assert event.merge_request_id == 123
    assert event.target_branch == "develop"
    assert event.merge_commit_sha.startswith("abc123")


def test_merge_event_from_pull_nested_merge_commit() -> None:
    payload = json.loads(
        (FIXTURES / "merge_request_merged_gitcode_commit_object.json").read_text()
    )
    attrs = payload["object_attributes"]
    event = merge_event_from_pull(
        attrs,
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )
    assert event is not None
    assert event.merge_commit_sha == "a2dc4c4637bb6ff94277cf73a85ff8e80b225c30"
    assert "github_pr: 42" in event.pr_description


def test_scanner_processes_new_merged_mr(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    webhook_event = parse_merge_event(payload)
    assert webhook_event is not None
    pull = payload["object_attributes"]
    pull["description"] = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 42",
            "github_repo: openJiuwen-ai/test-sync",
            "head_sha: abc123def4567890abcdef1234567890abcdef12",
            "base_branch: develop",
            "<!-- /bot1-mirror-meta -->",
        ]
    )

    mock_client = MagicMock()
    mock_client.pulls.list.return_value = [pull]
    handler._github.is_pr_open = MagicMock(return_value=False)  # type: ignore[method-assign]
    handler._github.create_pr_comment = MagicMock()  # type: ignore[method-assign]
    handler._github.close_pull_request = MagicMock()  # type: ignore[method-assign]
    handler._github.add_labels = MagicMock()  # type: ignore[method-assign]

    scanner = GitCodeMergeScanner(
        config,
        client_factory=lambda _target: mock_client,
    )
    results = scanner.scan(handler, store)

    assert len(results) == 1
    assert results[0].reason == "synced"
    assert store.is_processed(webhook_event.dedup_key)


def test_scanner_skips_already_processed(tmp_path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    event = parse_merge_event(payload)
    assert event is not None
    store.mark_processed(
        event.dedup_key,
        SyncRecord(
            repo=event.gitcode_repo_full,
            mr_id=event.merge_request_id,
            merge_sha=event.merge_commit_sha,
            target_branch=event.target_branch,
        ),
    )
    store.save()

    mock_client = MagicMock()
    mock_client.pulls.list.return_value = [payload["object_attributes"]]

    scanner = GitCodeMergeScanner(
        config,
        client_factory=lambda _target: mock_client,
    )
    results = scanner.scan(handler, store)

    assert results == []


def test_scanner_skips_stale_merged_mr(tmp_path) -> None:
    config = _config(tmp_path, poll_merged_max_age_seconds=86400)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)

    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    # Fixture merged_at is 2026-06-16 — older than 24h relative to "now".
    mock_client = MagicMock()
    mock_client.pulls.list.return_value = [payload["object_attributes"]]

    scanner = GitCodeMergeScanner(
        config,
        client_factory=lambda _target: mock_client,
    )
    results = scanner.scan(handler, store)

    assert results == []
