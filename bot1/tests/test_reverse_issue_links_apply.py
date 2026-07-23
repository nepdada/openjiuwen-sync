"""Reverse GitCode→GitHub issue-link writeback + state updates."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.handler import PREventHandler, _merge_issue_pairs
from bot1_pr_mirror.issue_links import GitCodeIssueLinkSet, ReverseIssueLinkPlan
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.state import JsonFileStateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _config(tmp_path: Path, *, bot3_state_file: Path | None = None) -> Bot1Config:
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
        bot3_state_file=bot3_state_file,
    )


def _event() -> PullRequestEvent:
    return PullRequestEvent(
        action="synchronize",
        delivery_id="",
        github_pr=123,
        head_repo="acme/demo",
        head_ref="feat",
        head_sha="a" * 40,
        base_repo="acme/demo",
        base_ref="main",
        base_sha="b" * 40,
        merged=False,
        pr_title="t",
        pr_url="u",
        github_user="alice",
    )


def test_merge_issue_pairs_keeps_forward_and_replaces_reverse() -> None:
    merged = _merge_issue_pairs(
        [(10, 20), (11, 21), (30, 40)],
        reverse_pairs=[(11, 99)],
        reverse_github_managed={11, 30},
    )
    assert merged == [(11, 99), (10, 20)]


def test_mirror_sync_record_roundtrips_reverse_state_fields(tmp_path: Path) -> None:
    store = JsonFileStateStore(tmp_path / "state.json")
    record = MirrorSyncRecord(
        state_key="acme/demo#1",
        github_pr=1,
        github_repo="acme/demo",
        mirror_branch="github-pr-1",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        pending_gitcode_issue_links=[22],
        linked_github_issues=[715],
        linked_issue_pairs=[(715, 22)],
    )
    store.upsert_sync(record)
    loaded = store.get_sync("acme/demo#1")
    assert loaded is not None
    assert loaded.pending_gitcode_issue_links == [22]
    assert loaded.linked_github_issues == [715]
    assert loaded.linked_issue_pairs == [(715, 22)]


def test_apply_reverse_issue_links_writes_github_and_updates_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
        linked_gitcode_issues=[20],  # forward echo — must be ignored
        linked_issue_pairs=[(10, 20)],
    )
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    mirror = MagicMock()
    mirror.read_linked_issue_set.return_value = GitCodeIssueLinkSet(
        api_numbers=[20, 21],
        body_managed_numbers=[20],
    )

    monkeypatch.setattr(
        handler,
        "_plan_reverse_mirror_issue_links",
        lambda **kwargs: ReverseIssueLinkPlan(
            mapped=[(715, 21)],
            pending_gitcode=[],
            ignored_gitcode=[20],
        ),
    )

    def _fake_retry(config, fn, **kwargs):
        return fn("token")

    ensure = MagicMock(return_value=[715])
    client = MagicMock()
    client.ensure_closing_issue_links = ensure
    client.__enter__.return_value = client
    client.__exit__.return_value = None

    monkeypatch.setattr("bot1_pr_mirror.handler.call_github_with_retry", _fake_retry)
    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: client)

    updated = handler._apply_reverse_issue_links(
        event=_event(),
        target=target,
        mirror=mirror,
        record=record,
    )

    ensure.assert_called_once_with("acme", "demo", 123, [715])
    assert updated.linked_github_issues == [715]
    assert updated.pending_gitcode_issue_links == []
    assert (715, 21) in updated.linked_issue_pairs
    assert (10, 20) in updated.linked_issue_pairs


def test_apply_reverse_issue_links_swallows_errors(tmp_path: Path, monkeypatch) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    handler = PREventHandler(config, store)
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
    )
    mirror = MagicMock()
    mirror.read_linked_issue_set.side_effect = RuntimeError("boom")

    updated = handler._apply_reverse_issue_links(
        event=_event(),
        target=MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror"),
        mirror=mirror,
        record=record,
    )
    assert updated.linked_github_issues == []
    assert updated.pending_gitcode_issue_links == []
