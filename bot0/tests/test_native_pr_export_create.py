"""Additional tests for native export PR creation recovery."""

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
from bot0_gitcode_sync.native_pr_exporter import NativePrExporter
from bot0_gitcode_sync.state.store import StateStore
from shared.config import MirrorMap, MirrorTarget

FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path: Path) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                gitcode_owner="openJiuwen",
                gitcode_repo="test-sync",
            )
        },
        github_fork_repos={"openJiuwen-ai/test-sync": "openjiuwenai/bot0-branches-test-sync"},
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


def _native_pull() -> SimpleNamespace:
    return SimpleNamespace(
        iid=42,
        title="Add feature",
        description="body",
        author=SimpleNamespace(username="alice"),
        source_branch="feature/foo",
        target_branch="develop",
        head=SimpleNamespace(sha="a3977a061293990bb059aeecae7c2a5f0d87182b"),
        merge_commit_sha="8e62d081234567890abcdef1234567890abcdef12",
    )


def test_exporter_probes_fork_with_fork_pat_not_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Private forks must be probed with GITHUB_FORK_TOKEN, not the App client."""
    from dataclasses import replace

    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["object_attributes"]["iid"] = 55
    event = parse_merge_event(payload)
    assert event is not None

    config = replace(
        _config(tmp_path),
        github_token="app-or-pat",
        github_fork_token="fork-pat",
        github_fork_token_configured=True,
    )
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _native_pull()
    github = MagicMock(spec=GitHubSyncClient, name="github-app")
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.return_value = 1
    github.create_pull_request.return_value = 88
    github.merge_pull_request_single_method.return_value = "merge"
    github.is_pr_merged.return_value = False
    github.is_pr_open.return_value = True
    github.create_pr_comment.return_value = 1
    github.add_labels.return_value = ["merged"]

    fork_client = MagicMock(spec=GitHubSyncClient, name="github-fork-pat")
    fork_client.repo_owner_login.return_value = "openjiuwenai"
    fork_client.get_branch_sha.return_value = "a3977a061293990bb059aeecae7c2a5f0d87182b"

    seen: dict[str, object] = {}

    def _ensure(client, *, upstream_repo: str, fork_repo: str) -> bool:
        seen["ensure"] = client
        return False

    def _verify(client, *, upstream_repo: str, fork_repo: str) -> None:
        seen["verify"] = client

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(exporter, "_github_fork_client", lambda: fork_client)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo", _ensure
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.verify_fork_belongs_to_upstream", _verify
    )
    monkeypatch.setattr(exporter, "_push_export_branch", MagicMock())

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 88
    assert seen["ensure"] is fork_client
    assert seen["verify"] is fork_client
    assert seen["ensure"] is not github
    fork_client.get_branch_sha.assert_called()
    fork_client.repo_owner_login.assert_called()
    github.get_branch_sha.assert_not_called()
    github.repo_owner_login.assert_not_called()


def test_exporter_reuses_existing_pr_on_duplicate_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["object_attributes"]["iid"] = 42
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _native_pull()
    github = MagicMock(spec=GitHubSyncClient)
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.return_value = "a3977a061293990bb059aeecae7c2a5f0d87182b"
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = 77
    github.commits_ahead.return_value = 1
    github.merge_pull_request_single_method.return_value = "merge"
    github.is_pr_merged.return_value = False
    github.is_pr_open.return_value = True
    github.create_pr_comment.return_value = 1
    github.add_labels.return_value = ["merged"]

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.verify_fork_belongs_to_upstream",
        MagicMock(),
    )
    monkeypatch.setattr(exporter, "_push_export_branch", MagicMock())

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 77
    github.create_pull_request.assert_not_called()


def test_exporter_retries_create_pr_when_head_not_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _native_pull()
    github = MagicMock(spec=GitHubSyncClient)
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.return_value = "a3977a061293990bb059aeecae7c2a5f0d87182b"
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.return_value = 1
    github.merge_pull_request_single_method.return_value = "merge"
    github.is_pr_merged.return_value = False
    github.is_pr_open.return_value = True
    github.create_pr_comment.return_value = 1
    github.add_labels.return_value = ["merged"]
    github.http_error_detail.return_value = "Validation Failed; errors=[{'message': 'not a valid'}]"

    fail_response = httpx.Response(
        422,
        request=httpx.Request("POST", "https://api.github.com/repos/x/pulls"),
        json={"message": "Validation Failed", "errors": [{"message": "not a valid"}]},
    )
    ok_response = 99
    github.create_pull_request.side_effect = [
        httpx.HTTPStatusError("422", request=fail_response.request, response=fail_response),
        ok_response,
    ]

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.verify_fork_belongs_to_upstream",
        MagicMock(),
    )
    monkeypatch.setattr(exporter, "_push_export_branch", MagicMock())
    monkeypatch.setattr("bot0_gitcode_sync.native_pr_exporter.time.sleep", lambda _seconds: None)

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 99
    assert github.create_pull_request.call_count == 2


def test_exporter_skips_when_already_in_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["object_attributes"]["iid"] = 45
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    head_sha = "61a6d58ed73e0976934f0fda7492ac2f7a4f24f7"
    merge_sha = "8e62d081234567890abcdef1234567890abcdef12"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = SimpleNamespace(
        iid=45,
        title="Add feature",
        description="body",
        author=SimpleNamespace(username="alice"),
        source_branch="feature/foo",
        target_branch="develop",
        head=SimpleNamespace(sha=head_sha),
        merge_commit_sha=merge_sha,
    )
    github = MagicMock(spec=GitHubSyncClient)
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.side_effect = [head_sha, merge_sha]
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.return_value = 0

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.verify_fork_belongs_to_upstream",
        MagicMock(),
    )
    monkeypatch.setattr(exporter, "_push_export_branch", MagicMock())

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number is None
    assert result.export_status == "skipped_in_base"
    assert result.skipped is True
    github.create_pull_request.assert_not_called()
    assert exporter._push_export_branch.call_count == 2
    github.delete_branch.assert_called_once()


def test_exporter_falls_back_to_merge_commit_when_head_in_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text(encoding="utf-8"))
    payload["object_attributes"]["iid"] = 45
    event = parse_merge_event(payload)
    assert event is not None

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    head_sha = "61a6d58ed73e0976934f0fda7492ac2f7a4f24f7"
    merge_sha = "de84a957747b657b93e7bb6159e628d610841b77"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = SimpleNamespace(
        iid=45,
        title="Add feature",
        description="body",
        author=SimpleNamespace(username="alice"),
        source_branch="feature/foo",
        target_branch="develop",
        head=SimpleNamespace(sha=head_sha),
        merge_commit_sha=merge_sha,
    )
    github = MagicMock(spec=GitHubSyncClient)
    github.repo_owner_login.return_value = "openjiuwenai"
    github.get_branch_sha.side_effect = [head_sha, merge_sha]
    github.branch_exists.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.commits_ahead.side_effect = [0, 1]
    github.create_pull_request.return_value = 88
    github.merge_pull_request_single_method.return_value = "merge"
    github.is_pr_merged.return_value = False
    github.is_pr_open.return_value = True
    github.add_labels.return_value = ["check-successful"]

    exporter = NativePrExporter(config, store, gitcode=gitcode, github=github)
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.ensure_github_fork_repo",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        "bot0_gitcode_sync.native_pr_exporter.verify_fork_belongs_to_upstream",
        MagicMock(),
    )
    push = MagicMock()
    monkeypatch.setattr(exporter, "_push_export_branch", push)

    result = exporter.export(
        event,
        github_repo="openJiuwen-ai/test-sync",
        workdir=tmp_path / "git",
        target=MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync"),
    )

    assert result.github_pr_number == 88
    assert push.call_count == 2
    assert push.call_args_list[0].kwargs["push_sha"] == head_sha
    assert push.call_args_list[1].kwargs["push_sha"] == merge_sha
    assert github.create_pull_request.call_count == 1
