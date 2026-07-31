"""Tests for GitCode-native MR export."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.github_client import GitHubSyncClient
from bot0_gitcode_sync.models.events import parse_merge_event
from bot0_gitcode_sync.native_pr_exporter import (
    NativeExportResult,
    NativePrExporter,
    build_github_pr_body,
    build_github_pr_title,
    export_branch_name,
    parse_mr_details,
    resolve_export_merge_commit_sha,
    resolve_export_push_sha,
)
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
        },
        github_fork_repos={"openJiuwen-ai/test-sync": "openJiuwen-bot/bot0-branches"},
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
        export_gitcode_native_pr=True,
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


def _native_pull() -> SimpleNamespace:
    return SimpleNamespace(
        iid=123,
        title="Add feature",
        description="Native GitCode PR body",
        author=SimpleNamespace(username="alice"),
        source_branch="feature/foo",
        target_branch="develop",
        head=SimpleNamespace(sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"),
        merge_commit_sha="abc123def4567890abcdef1234567890abcdef12",
        web_url="https://gitcode.com/openJiuwen/test-sync/merge_requests/123",
    )


def test_export_branch_name() -> None:
    name = export_branch_name(
        prefix="gitcode-mr-",
        merge_request_id=123,
        head_sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
    )
    assert name == "gitcode-mr-123-deadbee"


def test_resolve_export_push_sha_prefers_head() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None
    mr = parse_mr_details(_native_pull(), fallback=event)
    assert (
        resolve_export_push_sha(mr, event)
        == "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    )
    assert (
        resolve_export_merge_commit_sha(mr, event)
        == "abc123def4567890abcdef1234567890abcdef12"
    )


def test_resolve_export_push_sha_falls_back_to_merge_commit_without_head() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None
    pull = SimpleNamespace(
        iid=123,
        title="Add feature",
        description="",
        author=SimpleNamespace(username="alice"),
        source_branch="feature/foo",
        target_branch="develop",
        head=SimpleNamespace(sha=""),
        merge_commit_sha="abc123def4567890abcdef1234567890abcdef12",
    )
    mr = parse_mr_details(pull, fallback=event)
    assert (
        resolve_export_push_sha(mr, event)
        == "abc123def4567890abcdef1234567890abcdef12"
    )


def test_build_github_pr_title_and_body() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None
    mr = parse_mr_details(_native_pull(), fallback=event)
    assert (
        build_github_pr_title(mr, gitcode_repo="openJiuwen/test-sync")
        == "Add feature"
    )
    body = build_github_pr_body(mr)
    assert body.startswith("<!-- bot0-gitcode-native-export -->")
    assert "GitCode PR:" not in body
    assert "Paired:" not in body
    assert "Native GitCode PR body" in body
    assert "**Source branch:**" not in body

    paired = build_github_pr_body(
        mr,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=99,
        gitcode_repo_full="openJiuwen/test-sync",
    )
    assert (
        "Paired: [GitHub #99](https://github.com/openJiuwen-ai/test-sync/pull/99) "
        "↔ [GitCode !123](https://gitcode.com/openJiuwen/test-sync/merge_requests/123)"
    ) in paired
    assert "GitCode PR:" not in paired


def test_parse_mr_details_uses_head_ref_when_source_branch_missing() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None
    pull = SimpleNamespace(
        iid=48,
        title="test",
        description="",
        author=SimpleNamespace(username="alice"),
        source_branch="",
        target_branch="develop",
        head=SimpleNamespace(ref="develop", sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"),
        merge_commit_sha="abc123def4567890abcdef1234567890abcdef12",
    )
    mr = parse_mr_details(pull, fallback=event)
    assert mr.source_branch == "develop"
    body = build_github_pr_body(mr)
    assert body.startswith("<!-- bot0-gitcode-native-export -->")
    assert "GitCode PR:" not in body
    assert body == "<!-- bot0-gitcode-native-export -->"


def test_exporter_creates_branch_pr_and_merges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _native_pull()
    github = MagicMock(spec=GitHubSyncClient)
    github.create_pull_request.return_value = 99
    github.merge_pull_request_single_method.return_value = "merge"
    github.is_pr_merged.return_value = False
    github.is_pr_open.return_value = True
    github.create_pr_comment.return_value = 1
    github.add_labels.return_value = ["merged"]
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.return_value = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.return_value = 1

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        exporter,
        "_push_export_branch",
        MagicMock(),
    )

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git" / "openJiuwen__test-sync",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 99
    assert result.export_status == "merged"
    assert result.github_export_branch == "gitcode-mr-123-deadbee"
    github.create_pull_request.assert_called_once()
    create_kwargs = github.create_pull_request.call_args.kwargs
    assert create_kwargs["head"] == "openjiuwenai:gitcode-mr-123-deadbee"
    github.merge_pull_request_single_method.assert_called_once_with(
        "openJiuwen-ai/test-sync",
        99,
        merge_method="merge",
    )
    github.add_labels.assert_any_call("openJiuwen-ai/test-sync", 99, ["check-successful"])
    github.delete_branch.assert_called_once_with(
        "openJiuwen-bot/bot0-branches",
        "gitcode-mr-123-deadbee",
    )
    github.create_pr_comment.assert_not_called()
    saved = store.get_native_export(event.dedup_key)
    assert saved is not None
    assert saved.github_pr_number == 99


def test_exporter_merge_405_is_non_fatal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _native_pull()
    github = MagicMock(spec=GitHubSyncClient)
    github.create_pull_request.return_value = 99
    response = httpx.Response(
        405,
        request=httpx.Request("PUT", "https://api.github.com/x"),
        json={"message": "not mergeable"},
    )
    github.merge_pull_request_single_method.side_effect = httpx.HTTPStatusError(
        "merge failed",
        request=response.request,
        response=response,
    )
    github.is_pr_merged.return_value = False
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.return_value = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.return_value = 1

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(exporter, "_push_export_branch", MagicMock())

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 99
    assert result.export_status == "succeeded"
    github.create_pr_comment.assert_not_called()


def test_exporter_resumes_existing_pr(tmp_path: Path) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    from bot0_gitcode_sync.state.store import NativeExportRecord

    store.mark_native_export(
        event.dedup_key,
        NativeExportRecord(
            gitcode_repo=event.gitcode_repo_full,
            merge_request_id=event.merge_request_id,
            merge_commit_sha=event.merge_commit_sha,
            github_repo="openJiuwen-ai/test-sync",
            github_fork_repo="openJiuwen-bot/bot0-branches",
            github_pr_number=77,
            github_export_branch="gitcode-mr-123-deadbee",
            export_status="succeeded",
            merge_method="merge",
        ),
    )
    store.save()

    gitcode = MagicMock()
    github = MagicMock(spec=GitHubSyncClient)
    github.is_pr_merged.return_value = True

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.skipped is True
    assert result.github_pr_number == 77
    gitcode.pulls.get.assert_not_called()
    github.create_pull_request.assert_not_called()
    github.delete_branch.assert_called_once_with(
        "openJiuwen-bot/bot0-branches",
        "gitcode-mr-123-deadbee",
    )


def test_post_sync_actions_deletes_fork_branch_when_pr_merged(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    github = MagicMock(spec=GitHubSyncClient)
    github.is_pr_merged.return_value = True

    exporter = NativePrExporter(config, store, gitcode=MagicMock(), github=github)
    exporter.post_sync_actions(
        "openJiuwen-ai/test-sync",
        NativeExportResult(
            github_pr_number=33,
            github_export_branch="gitcode-mr-46-42cef48",
            github_fork_repo="openjiuwenai/bot0-branches-test-sync",
            export_status="succeeded",
            merge_method="merge",
            merge_request_id=46,
        ),
    )

    github.delete_branch.assert_called_once_with(
        "openjiuwenai/bot0-branches-test-sync",
        "gitcode-mr-46-42cef48",
    )


def test_post_sync_skips_fork_delete_when_export_already_merged(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    github = MagicMock(spec=GitHubSyncClient)

    exporter = NativePrExporter(config, store, gitcode=MagicMock(), github=github)
    exporter.post_sync_actions(
        "openJiuwen-ai/test-sync",
        NativeExportResult(
            github_pr_number=33,
            github_export_branch="gitcode-mr-46-42cef48",
            github_fork_repo="openjiuwenai/bot0-branches-test-sync",
            export_status="merged",
            merge_method="merge",
            merge_request_id=46,
        ),
    )

    github.delete_branch.assert_not_called()
