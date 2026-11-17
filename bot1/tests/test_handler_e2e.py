"""End-to-end handler test with mocked Git + GitCode."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.git_sync import GitMirrorSync
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.metadata import build_mirror_body
from bot1_pr_mirror.models.events import parse_pull_request_event
from bot1_pr_mirror.models.state import MirrorSnapshot, MirrorSyncRecord
from bot1_pr_mirror.naming import mirror_branch_name
from bot1_pr_mirror.state import JsonFileStateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


FIXTURES = Path(__file__).parent / "fixtures"


def _config(tmp_path: Path) -> Bot1Config:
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
        bot3_state_file=None,
        # The mocked GitCode MR stays "open" forever; do not poll for a merge.
        merged_verify_timeout_seconds=0.0,
        merged_verify_interval_seconds=0.1,
    )


def _mock_gitcode_client() -> MagicMock:
    client = MagicMock()
    client.pulls.list.return_value = []
    client.pulls.list_issues.return_value = []
    created = SimpleNamespace(number=42, iid=42)
    client.pulls.create.return_value = created
    client.pulls.update.return_value = created
    client.pulls.get.return_value = {"state": "open", "description": ""}
    client.pulls.request_test.return_value = None
    client.pulls.add_testers.return_value = []
    client.pulls.add_labels.return_value = []
    client.issues.update.return_value = None
    client.issues.create_comment.return_value = None
    client.users.me.return_value = SimpleNamespace(login="ci-bot")
    branch_detail = SimpleNamespace(commit=SimpleNamespace(id="abc123def4567890abcdef1234567890abcdef12"))
    client.branches.get.return_value = branch_detail
    return client


def _pull_get_with_body(event, *, state: str = "open") -> dict:
    return {
        "state": state,
        "description": build_mirror_body(
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=event.head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=event.base_sha,
            github_user=event.github_user,
        ),
    }


@pytest.fixture
def opened_event():
    payload = json.loads((FIXTURES / "pull_request_opened.json").read_text())
    return parse_pull_request_event(payload, delivery_id="e-open-1")


@pytest.fixture
def sync_event():
    payload = json.loads((FIXTURES / "pull_request_synchronize.json").read_text())
    return parse_pull_request_event(payload, delivery_id="e-sync-1")


@pytest.fixture
def closed_event():
    payload = json.loads((FIXTURES / "pull_request_closed.json").read_text())
    return parse_pull_request_event(payload, delivery_id="e-close-1")


@pytest.fixture
def mirror_gate_ready():
    with patch("bot1_pr_mirror.handler.GitHubPRGate") as mock_cls:
        mock_cls.return_value.__enter__.return_value.is_ready_for_mirror.return_value = {
            "ready": True,
            "reason": "ready",
        }
        yield mock_cls


@pytest.fixture
def fork_event():
    payload = json.loads((FIXTURES / "pull_request_opened_fork.json").read_text())
    return parse_pull_request_event(payload, delivery_id="e-fork-1")


def test_opened_queues_pending_pr_without_gitcode_sync(tmp_path: Path, opened_event) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()

    with PREventHandler(config, store, gitcode_client=gitcode) as handler:
        result = handler.handle(opened_event)

    assert result.skipped is False
    assert result.reason == "queued"
    gitcode.pulls.create.assert_not_called()
    pending = store.get_pending_pr("acme/demo#123")
    assert pending is not None
    assert pending.github_pr == 123
    assert pending.head_sha == opened_event.head_sha
    assert pending.last_action == "opened"


def test_synchronize_updates_pending_pr_without_gitcode_sync(
    tmp_path: Path, opened_event, sync_event
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()

    with PREventHandler(config, store, gitcode_client=gitcode) as handler:
        handler.handle(opened_event)
        result = handler.handle(sync_event)

    assert result.reason == "queued"
    gitcode.pulls.create.assert_not_called()
    pending = store.get_pending_pr("acme/demo#123")
    assert pending is not None
    assert pending.head_sha == sync_event.head_sha
    assert pending.last_action == "synchronize"
    assert len(store.list_pending_prs()) == 1


def test_duplicate_delivery_is_skipped(tmp_path: Path, opened_event) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()

    with PREventHandler(config, store, gitcode_client=gitcode) as handler:
        first = handler.handle(opened_event)
        second = handler.handle(opened_event)

    assert first.skipped is False
    assert second.skipped is True
    assert second.reason == "duplicate_delivery"
    assert len(store.list_pending_prs()) == 1


def test_unmapped_github_repo_is_skipped(tmp_path: Path, opened_event) -> None:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(entries={"other/repo": target}, default=None),
    )
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()

    with PREventHandler(config, store, gitcode_client=gitcode) as handler:
        result = handler.handle(opened_event)

    assert result.skipped is True
    assert result.reason == "unmapped_github_repo"
    assert store.list_pending_prs() == []
    # Do not consume the delivery: another bot1 instance that maps this repo
    # (e.g. studio) may still need to process the same webhook id.
    assert not store.is_delivery_processed(opened_event.delivery_id)


def test_unmapped_delivery_can_be_handled_by_mapped_instance(
    tmp_path: Path, opened_event
) -> None:
    other = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="other")
    mapped = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    store = JsonFileStateStore(tmp_path / "state.json")
    gitcode = _mock_gitcode_client()

    unmapped_config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(entries={"other/repo": other}, default=None),
    )
    mapped_config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(entries={opened_event.github_repo: mapped}, default=None),
    )

    with PREventHandler(unmapped_config, store, gitcode_client=gitcode) as handler:
        first = handler.handle(opened_event)
    assert first.reason == "unmapped_github_repo"
    assert not store.is_delivery_processed(opened_event.delivery_id)

    with PREventHandler(mapped_config, store, gitcode_client=gitcode) as handler:
        second = handler.handle(opened_event)
    assert second.reason == "queued"
    assert store.is_delivery_processed(opened_event.delivery_id)
    assert store.get_pending_pr(opened_event.state_key) is not None


def test_closed_removes_pending_pr(tmp_path: Path, opened_event, closed_event) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()

    with PREventHandler(config, store, gitcode_client=gitcode) as handler:
        handler.handle(opened_event)
        assert store.get_pending_pr("acme/demo#123") is not None
        result = handler.handle(closed_event)

    assert result.reason == "cleaned"
    assert store.get_pending_pr("acme/demo#123") is None


def test_fork_pr_fetches_pull_head_from_upstream(
    tmp_path: Path, fork_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = fork_event.head_sha
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            result = handler.execute_sync(fork_event)

    assert result.reason == "synced"
    assert fork_event.is_fork_pr is True
    git_sync.fetch_pr_head_sha.assert_called_once_with(456, expected_sha=fork_event.head_sha)
    expected_branch = mirror_branch_name(456, fork_event.head_sha)
    git_sync.push_pr_head_to_mirror_branch.assert_called_once_with(expected_branch)
    create_body = gitcode.pulls.create.call_args.kwargs["body"]
    assert "head_repo: alice/demo" in create_body
    assert "base_repo: acme/demo" in create_body
    assert "github_user: alice" in create_body


def test_execute_sync_creates_mirror_pr_and_triggers_ci(
    tmp_path: Path, opened_event, mirror_gate_ready
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    expected_branch = mirror_branch_name(opened_event.github_pr, opened_event.head_sha)
    assert result.skipped is False
    assert result.reason == "synced"
    assert result.mirror_branch == expected_branch
    assert result.gitcode_pr_number == 42
    assert result.ci_triggered is False
    gitcode.pulls.create.assert_called_once()
    gitcode.pulls.add_labels.assert_called_once_with(
        number=42,
        labels=["github-mirror"],
        owner="gc-org",
        repo="demo-mirror",
    )
    create_kwargs = gitcode.pulls.create.call_args.kwargs
    assert create_kwargs["labels"] == ["github-mirror"]
    assert create_kwargs["head"] == expected_branch
    assert "head_repo: acme/demo" in create_kwargs["body"]
    assert "base_repo: acme/demo" in create_kwargs["body"]
    assert "github_user: octocat" in create_kwargs["body"]
    gitcode.pulls.request_test.assert_not_called()
    mock_github_cls.return_value.__enter__.return_value.mark_ci_running.assert_called_once_with(
        "acme/demo",
        123,
    )
    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert len(record.snapshots) == 1
    assert record.snapshots[0].mirror_branch == expected_branch
    assert record.snapshots[0].base_sha == opened_event.base_sha
    assert record.last_base_sha == opened_event.base_sha


def test_execute_sync_caps_snapshots(tmp_path: Path, opened_event, mirror_gate_ready) -> None:
    config = replace(_config(tmp_path), sync_snapshots_max=2)
    store = JsonFileStateStore(config.state_file)
    branch = mirror_branch_name(opened_event.github_pr)
    store.upsert_sync(
        MirrorSyncRecord(
            state_key=opened_event.state_key,
            github_pr=opened_event.github_pr,
            github_repo=opened_event.github_repo,
            mirror_branch=branch,
            base_branch=opened_event.base_branch,
            gitcode_owner="gc-org",
            gitcode_repo="demo-mirror",
            gitcode_pr_number=42,
            status="active",
            snapshots=[
                MirrorSnapshot(
                    mirror_branch=branch,
                    head_sha=f"{i:040x}",
                    gitcode_pr_number=42,
                )
                for i in range(3)
            ],
        )
    )
    gitcode = _mock_gitcode_client()
    gitcode.pulls.list.return_value = [_open_mirror_pull(opened_event)]
    gitcode.pulls.get.return_value = _pull_get_with_body(opened_event)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = opened_event.head_sha

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)

    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert len(record.snapshots) == 2
    assert record.snapshots[-1].head_sha == opened_event.head_sha


def test_execute_sync_skips_when_mirror_gate_not_ready(tmp_path: Path, opened_event) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRGate") as mock_gate_cls:
        mock_gate_cls.return_value.__enter__.return_value.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    assert result.skipped is True
    assert result.reason == "cla_not_signed"
    git_sync.fetch_pr_head_sha.assert_not_called()
    git_sync.push_pr_head_to_mirror_branch.assert_not_called()
    gitcode.pulls.create.assert_not_called()
    assert store.find_by_github_pr("acme/demo", 123) is None


def test_reusing_existing_mirror_pr_still_triggers_ci_and_labels_github(
    tmp_path: Path, opened_event, mirror_gate_ready
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    expected_branch = mirror_branch_name(opened_event.github_pr, opened_event.head_sha)
    existing_pull = SimpleNamespace(
        number=99,
        iid=99,
        source_branch=expected_branch,
        body=build_mirror_body(
            github_pr=opened_event.github_pr,
            head_repo=opened_event.head_repo,
            head_ref=opened_event.head_ref,
            head_sha=opened_event.head_sha,
            base_repo=opened_event.base_repo,
            base_ref=opened_event.base_ref,
            base_sha=opened_event.base_sha,
            github_user=opened_event.github_user,
        ),
    )
    gitcode.pulls.list.return_value = [existing_pull]
    gitcode.pulls.get.return_value = _pull_get_with_body(opened_event)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=MagicMock(), gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    assert result.reason == "synced"
    assert result.gitcode_pr_number == 99
    assert result.ci_triggered is False
    gitcode.pulls.create.assert_not_called()
    gitcode.pulls.add_labels.assert_called_once_with(
        number=99,
        labels=["github-mirror"],
        owner="gc-org",
        repo="demo-mirror",
    )
    gitcode.pulls.update.assert_called()
    gitcode.pulls.request_test.assert_not_called()
    mock_github_cls.return_value.__enter__.return_value.mark_ci_running.assert_called_once_with(
        "acme/demo",
        123,
    )


def _open_mirror_pull(event, *, number: int = 42) -> SimpleNamespace:
    branch = mirror_branch_name(event.github_pr)
    return SimpleNamespace(
        number=number,
        iid=number,
        source_branch=branch,
        body=build_mirror_body(
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=event.head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=event.base_sha,
            github_user=event.github_user,
        ),
    )


def test_execute_sync_recreates_mirror_pr_when_gitcode_mr_closed(
    tmp_path: Path, opened_event, sync_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.side_effect = [opened_event.head_sha, sync_event.head_sha]
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    gitcode.pulls.create.side_effect = [
        SimpleNamespace(number=42, iid=42),
        SimpleNamespace(number=99, iid=99),
    ]
    gitcode.pulls.get.return_value = {"state": "closed"}

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.list.return_value = []
            result = handler.execute_sync(sync_event)

    assert result.reason == "synced"
    assert result.gitcode_pr_number == 99
    assert gitcode.pulls.create.call_count == 2
    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert record.gitcode_pr_number == 99


def test_execute_sync_recreates_when_same_sha_but_gitcode_mr_closed(
    tmp_path: Path, opened_event, mirror_gate_ready
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()
    gitcode.pulls.create.return_value = SimpleNamespace(number=99, iid=99)
    gitcode.pulls.get.return_value = {"state": "closed"}
    gitcode.branches.get.return_value = SimpleNamespace(
        commit=SimpleNamespace(id=opened_event.head_sha)
    )
    gitcode.pulls.list.return_value = []

    record = MirrorSyncRecord(
        state_key=opened_event.state_key,
        github_pr=opened_event.github_pr,
        github_repo=opened_event.github_repo,
        mirror_branch=mirror_branch_name(opened_event.github_pr),
        base_branch=opened_event.base_branch,
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
        last_head_sha=opened_event.head_sha,
        status="active",
    )
    store.upsert_sync(record)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=MagicMock(), gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    assert result.reason == "synced"
    assert result.gitcode_pr_number == 99
    gitcode.pulls.create.assert_called_once()


def test_execute_sync_synchronize_reuses_mirror_pr_and_branch(
    tmp_path: Path, opened_event, sync_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.side_effect = [opened_event.head_sha, sync_event.head_sha]
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    gitcode.pulls.create.return_value = SimpleNamespace(number=42, iid=42)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.list.return_value = [_open_mirror_pull(opened_event)]
            gitcode.pulls.get.return_value = _pull_get_with_body(sync_event)
            result = handler.execute_sync(sync_event)

    stable_branch = mirror_branch_name(opened_event.github_pr)
    assert stable_branch == mirror_branch_name(sync_event.github_pr, sync_event.head_sha)
    assert result.reason == "synced"
    assert result.mirror_branch == stable_branch
    assert result.gitcode_pr_number == 42
    gitcode.pulls.create.assert_called_once()
    assert gitcode.pulls.add_labels.call_count == 2
    gitcode.pulls.update.assert_called()
    assert git_sync.push_pr_head_to_mirror_branch.call_args_list == [
        ((stable_branch,),),
        ((stable_branch,),),
    ]
    record = store.find_by_github_pr("acme/demo", 123)
    assert len(record.snapshots) == 2
    assert {s.mirror_branch for s in record.snapshots} == {stable_branch}
    assert {s.head_sha for s in record.snapshots} == {opened_event.head_sha, sync_event.head_sha}


def test_synchronize_reuses_mirror_pr_and_posts_meta_comment_when_description_stale(
    tmp_path: Path, opened_event, sync_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.side_effect = [opened_event.head_sha, sync_event.head_sha]
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    gitcode.pulls.create.side_effect = [
        SimpleNamespace(number=38, iid=38),
    ]
    stale = {"state": "open", "description": _pull_get_with_body(opened_event)["description"]}

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.list.return_value = [_open_mirror_pull(opened_event, number=38)]
            gitcode.pulls.get.return_value = stale
            result = handler.execute_sync(sync_event)

    assert result.reason == "synced"
    assert result.gitcode_pr_number == 38
    gitcode.pulls.create.assert_called_once()
    gitcode.issues.create_comment.assert_called_once()
    comment_body = gitcode.issues.create_comment.call_args.kwargs["body"]
    assert sync_event.head_sha in comment_body
    close_calls = [
        call.kwargs for call in gitcode.pulls.update.call_args_list if call.kwargs.get("state") == "closed"
    ]
    assert not close_calls


def test_optional_request_test_when_trigger_enabled(
    tmp_path: Path, opened_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), trigger_codearts_ci=True)
    store = JsonFileStateStore(config.state_file)
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=MagicMock(), gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    assert result.ci_triggered is True
    gitcode.pulls.request_test.assert_called_once()
    mock_github_cls.return_value.__enter__.return_value.mark_ci_running.assert_called_once()


def test_closed_cleans_all_mirror_branches(
    tmp_path: Path, opened_event, sync_event, closed_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.side_effect = [
        opened_event.head_sha,
        sync_event.head_sha,
    ]
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    gitcode.pulls.create.return_value = SimpleNamespace(number=42, iid=42)

    with patch("bot1_pr_mirror.handler.GitHubPRClient"):
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.list.return_value = [_open_mirror_pull(opened_event)]
            handler.execute_sync(sync_event)
            result = handler.handle(closed_event)

    stable_branch = mirror_branch_name(opened_event.github_pr)
    assert result.reason == "cleaned"
    gitcode.pulls.update.assert_called()
    deleted = {call.args[0] for call in git_sync.delete_mirror_branch.call_args_list}
    assert deleted == {stable_branch}
    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert record.status == "cleaned"


def test_create_mirror_pr_retries_after_missing_branch_error(
    tmp_path: Path,
    opened_event,
    mirror_gate_ready,
) -> None:
    target = MirrorTarget(
        gitcode_owner="openJiuwen",
        gitcode_repo="agent-core",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-agent-core",
    )
    config = replace(
        _config(tmp_path),
        skip_git_sync=False,
        mirror_map=MirrorMap(entries={"acme/demo": target}),
    )
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = opened_event.head_sha
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    missing_branch = GitCodeAPIError(
        "missing branch",
        status_code=404,
        payload={
            "error_message": "Can not find the branch: github-pr-123 in project: bot1-branches-agent-core"
        },
    )
    gitcode.pulls.create.side_effect = [
        missing_branch,
        SimpleNamespace(number=77, iid=77),
    ]

    with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
        mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            result = handler.execute_sync(opened_event)

    assert result.reason == "synced"
    assert result.gitcode_pr_number == 77
    assert gitcode.pulls.create.call_count == 2
    assert git_sync.push_pr_head_to_mirror_branch.call_count == 2
    create_kwargs = gitcode.pulls.create.call_args.kwargs
    assert create_kwargs["head"] == "openjiuwen-sync:github-pr-123"


def _run_closed_after_sync(
    tmp_path: Path,
    opened_event,
    closed_event,
    *,
    mirror_pull: dict,
    **config_overrides,
):
    """Sync one mirror MR, then deliver ``closed_event`` while GitCode reports ``mirror_pull``."""
    config = replace(_config(tmp_path), skip_git_sync=False, **config_overrides)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = opened_event.head_sha
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient"):
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.update.reset_mock()
            gitcode.pulls.get.reset_mock()
            gitcode.pulls.get.return_value = mirror_pull
            result = handler.handle(closed_event)
    return result, gitcode, git_sync, store


def _close_calls(gitcode: MagicMock) -> list:
    return [c for c in gitcode.pulls.update.call_args_list if c.kwargs.get("state") == "closed"]


def test_closed_merged_pr_keeps_mirror_pr_merged(
    tmp_path: Path, opened_event, closed_event, mirror_gate_ready
) -> None:
    assert closed_event.merged is True

    result, gitcode, git_sync, store = _run_closed_after_sync(
        tmp_path, opened_event, closed_event, mirror_pull={"state": "merged"}
    )

    assert result.reason == "cleaned"
    assert _close_calls(gitcode) == []
    deleted = {call.args[0] for call in git_sync.delete_mirror_branch.call_args_list}
    assert deleted == {mirror_branch_name(opened_event.github_pr)}
    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert record.status == "cleaned"

def test_closed_merged_pr_waits_for_gitcode_auto_merge(
    tmp_path: Path, opened_event, closed_event, mirror_gate_ready, monkeypatch
) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    config = replace(
        _config(tmp_path),
        skip_git_sync=False,
        merged_verify_timeout_seconds=60.0,
        merged_verify_interval_seconds=1.0,
    )
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = opened_event.head_sha
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient"):
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.update.reset_mock()
            gitcode.pulls.get.reset_mock()
            gitcode.pulls.get.side_effect = [
                {"state": "open"},
                {"state": "open"},
                {"state": "merged"},
            ]
            result = handler.handle(closed_event)

    assert result.reason == "cleaned"
    assert gitcode.pulls.get.call_count == 3
    assert _close_calls(gitcode) == []


def test_closed_merged_pr_closes_mirror_pr_that_never_merges(
    tmp_path: Path, opened_event, closed_event, mirror_gate_ready
) -> None:
    result, gitcode, git_sync, store = _run_closed_after_sync(
        tmp_path,
        opened_event,
        closed_event,
        mirror_pull={"state": "open"},
        merged_verify_timeout_seconds=0.0,
    )

    assert result.reason == "cleaned"
    close_calls = _close_calls(gitcode)
    assert len(close_calls) == 1
    assert close_calls[0].kwargs["number"] == 42
    deleted = {call.args[0] for call in git_sync.delete_mirror_branch.call_args_list}
    assert deleted == {mirror_branch_name(opened_event.github_pr)}
    record = store.find_by_github_pr("acme/demo", 123)
    assert record is not None
    assert record.status == "cleaned"


def test_closed_without_merge_closes_mirror_pr_without_polling(
    tmp_path: Path, opened_event, closed_event, mirror_gate_ready
) -> None:
    unmerged = replace(closed_event, merged=False)

    result, gitcode, _git_sync, _store = _run_closed_after_sync(
        tmp_path,
        opened_event,
        unmerged,
        mirror_pull={"state": "merged"},
        merged_verify_timeout_seconds=60.0,
    )

    assert result.reason == "cleaned"
    assert len(_close_calls(gitcode)) == 1
    gitcode.pulls.get.assert_not_called()


def test_closed_merged_pr_closes_mirror_pr_when_state_check_fails(
    tmp_path: Path, opened_event, closed_event, mirror_gate_ready
) -> None:
    config = replace(_config(tmp_path), skip_git_sync=False)
    store = JsonFileStateStore(config.state_file)
    git_sync = MagicMock(spec=GitMirrorSync)
    git_sync.fetch_pr_head_sha.return_value = opened_event.head_sha
    gitcode = _mock_gitcode_client()
    gitcode.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)

    with patch("bot1_pr_mirror.handler.GitHubPRClient"):
        with PREventHandler(config, store, git_sync=git_sync, gitcode_client=gitcode) as handler:
            handler.execute_sync(opened_event)
            gitcode.pulls.update.reset_mock()
            gitcode.pulls.get.side_effect = GitCodeAPIError("rate limited", status_code=429)
            result = handler.handle(closed_event)

    assert result.reason == "cleaned"
    assert len(_close_calls(gitcode)) == 1
