"""Tests for Bot0 branch create/delete push handling."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.handler import MergeEventHandler
from bot0_gitcode_sync.models.events import parse_push_branch_event
from bot0_gitcode_sync.state.store import StateStore
from shared.config import MirrorMap, MirrorTarget


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path: Path, **overrides: object) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        }
    )
    defaults = dict(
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
        poll_merged_max_age_seconds=86400,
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
    defaults.update(overrides)
    return Bot0Config(**defaults)


def test_handler_branch_create_calls_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    event = parse_push_branch_event(payload)
    assert event is not None

    config = _config(tmp_path, skip_git_sync=False)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    sync = MagicMock(return_value="1832867dfe4093b3550d8b3a2983e62ef28970b9")
    monkeypatch.setattr(handler, "_sync_named_branch", sync)

    result = handler.handle_branch_push(event)
    assert result.skipped is False
    assert result.reason == "branch_create"
    sync.assert_called_once()
    assert sync.call_args.kwargs["branch"] == "test-branch"
    assert store.is_processed(event.dedup_key)


def test_handler_branch_delete_calls_github_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = json.loads((FIXTURES / "push_branch_delete.json").read_text(encoding="utf-8"))
    event = parse_push_branch_event(payload)
    assert event is not None

    config = _config(tmp_path, skip_git_sync=False)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    delete = MagicMock()
    monkeypatch.setattr(handler, "_delete_github_branch", delete)

    result = handler.handle_branch_push(event)
    assert result.skipped is False
    assert result.reason == "branch_delete"
    delete.assert_called_once()
    assert delete.call_args.args[1] == "test-branch"
    assert store.is_processed(event.dedup_key)


def test_handler_branch_create_skip_git_sync(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "push_branch_create.json").read_text(encoding="utf-8"))
    event = parse_push_branch_event(payload)
    assert event is not None

    config = _config(tmp_path, skip_git_sync=True)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    result = handler.handle_branch_push(event)
    assert result.reason == "branch_create"
    assert result.github_push_sha == event.commit_sha


def test_handler_recreate_after_delete_same_tip_resyncs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_payload = json.loads(
        (FIXTURES / "push_branch_create.json").read_text(encoding="utf-8")
    )
    delete_payload = json.loads(
        (FIXTURES / "push_branch_delete.json").read_text(encoding="utf-8")
    )
    # Same tip SHA for delete-then-recreate (the stuck case with sha-in-key).
    tip = "1832867dfe4093b3550d8b3a2983e62ef28970b9"
    delete_payload["before"] = tip
    delete_payload["git_branch"] = "test-branch"
    create2 = dict(create_payload)

    create = parse_push_branch_event(create_payload)
    delete = parse_push_branch_event(delete_payload)
    recreate = parse_push_branch_event(create2)
    assert create is not None and delete is not None and recreate is not None
    assert create.dedup_key == recreate.dedup_key

    config = _config(tmp_path, skip_git_sync=False)
    store = StateStore(config.state_file)
    handler = MergeEventHandler(config, store)
    sync = MagicMock(return_value=tip)
    delete_gh = MagicMock()
    monkeypatch.setattr(handler, "_sync_named_branch", sync)
    monkeypatch.setattr(handler, "_delete_github_branch", delete_gh)

    assert handler.handle_branch_push(create).reason == "branch_create"
    assert handler.handle_branch_push(delete).reason == "branch_delete"
    assert store.is_processed(create.dedup_key) is False
    assert store.is_processed(delete.dedup_key) is True

    again = handler.handle_branch_push(recreate)
    assert again.reason == "branch_create"
    assert sync.call_count == 2
    assert store.is_processed(create.dedup_key) is True
    assert store.is_processed(delete.dedup_key) is False
