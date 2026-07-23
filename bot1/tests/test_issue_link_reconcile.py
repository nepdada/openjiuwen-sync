"""Active mirror issue-link reconcile (sidebar links without webhook)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.state import MirrorSyncRecord
from bot1_pr_mirror.poller import PendingMirrorPoller
from bot1_pr_mirror.state import JsonFileStateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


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
    )


def test_poller_reconciles_issue_links_for_active_sync_without_pending(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
        last_head_sha="abc123def4567890abcdef1234567890abcdef12",
        status="active",
        pending_github_issue_links=[],
        linked_gitcode_issues=[],
    )
    store.upsert_sync(record)

    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    forward_updated = MirrorSyncRecord(
        state_key=record.state_key,
        github_pr=record.github_pr,
        github_repo=record.github_repo,
        mirror_branch=record.mirror_branch,
        base_branch=record.base_branch,
        gitcode_owner=record.gitcode_owner,
        gitcode_repo=record.gitcode_repo,
        gitcode_pr_number=record.gitcode_pr_number,
        last_head_sha=record.last_head_sha,
        status="active",
        linked_gitcode_issues=[20],
    )
    handler.reconcile_issue_links.return_value = forward_updated
    handler.apply_reverse_issue_links.return_value = forward_updated

    poller = PendingMirrorPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: handler,
        github_scan=False,
    )
    poller.run_once(log_waiting=False)

    handler.reconcile_issue_links.assert_called_once()
    called = handler.reconcile_issue_links.call_args.args[0]
    assert called.state_key == "acme/demo#123"
    assert called.pending_github_issue_links == []

    handler.apply_reverse_issue_links.assert_called_once()
    reverse_arg = handler.apply_reverse_issue_links.call_args.args[0]
    assert reverse_arg.state_key == "acme/demo#123"
    assert reverse_arg.linked_gitcode_issues == [20]


def test_poller_runs_reverse_even_when_forward_reconcile_fails(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
        status="active",
        linked_gitcode_issues=[20],
    )
    store.upsert_sync(record)

    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.reconcile_issue_links.side_effect = RuntimeError("forward boom")
    handler.apply_reverse_issue_links.return_value = record

    poller = PendingMirrorPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: handler,
        github_scan=False,
    )
    poller.run_once(log_waiting=False)

    handler.apply_reverse_issue_links.assert_called_once()
    assert handler.apply_reverse_issue_links.call_args.args[0].state_key == "acme/demo#123"


def test_handler_reconcile_issue_links_runs_without_pending_list(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    record = MirrorSyncRecord(
        state_key="acme/demo#123",
        github_pr=123,
        github_repo="acme/demo",
        mirror_branch="github-pr-123",
        base_branch="main",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        gitcode_pr_number=42,
        last_head_sha="abc123def4567890abcdef1234567890abcdef12",
        status="active",
        pending_github_issue_links=[],
    )
    store.upsert_sync(record)

    handler = PREventHandler(config, store)
    applied: list[MirrorSyncRecord] = []

    def _fake_apply(**kwargs):
        rec = kwargs["record"]
        rec.linked_gitcode_issues = [456]
        rec.pending_github_issue_links = []
        applied.append(rec)
        return rec

    monkeypatch.setattr(handler, "_apply_issue_links", _fake_apply)
    monkeypatch.setattr(handler, "_mirror_service", MagicMock())

    updated = handler.reconcile_issue_links(record)

    assert applied
    assert updated.linked_gitcode_issues == [456]
    saved = store.get_sync("acme/demo#123")
    assert saved is not None
    assert saved.linked_gitcode_issues == [456]


def test_apply_issue_links_ignores_reverse_echo_and_keeps_reverse_pairs(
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
        linked_gitcode_issues=[20],
        linked_github_issues=[715],  # reverse-written echo
        linked_issue_pairs=[(10, 20), (715, 21)],
    )
    from bot1_pr_mirror.models.events import PullRequestEvent
    from shared.config.mirror_map import MirrorTarget

    event = PullRequestEvent(
        action="edited",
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
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    mirror = MagicMock()
    mirror.ensure_issue_links.return_value = [20]

    monkeypatch.setattr(handler, "_list_github_closing_issues", lambda _event: [10, 715])
    captured: dict = {}

    def _fake_plan(*args, **kwargs):
        captured["ignore"] = list(kwargs.get("ignore_github_numbers") or [])
        from bot1_pr_mirror.issue_links import IssueLinkPlan

        return IssueLinkPlan(
            mapped=[(10, 20)],
            pending_github=[],
            ignored_github=list(kwargs.get("ignore_github_numbers") or []),
        )

    monkeypatch.setattr(handler, "_plan_mirror_issue_links", _fake_plan)

    updated = handler._apply_issue_links(
        event=event, target=target, mirror=mirror, record=record
    )

    mirror.ensure_issue_links.assert_called_once_with(42, [20])
    assert captured["ignore"] == [715]
    assert updated.linked_gitcode_issues == [20]
    assert updated.linked_github_issues == [715]
    assert (10, 20) in updated.linked_issue_pairs
    assert (715, 21) in updated.linked_issue_pairs


def test_apply_issue_links_swallows_errors(tmp_path: Path, monkeypatch) -> None:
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
        linked_github_issues=[715],
    )
    from bot1_pr_mirror.models.events import PullRequestEvent
    from shared.config.mirror_map import MirrorTarget

    event = PullRequestEvent(
        action="edited",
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
    monkeypatch.setattr(
        handler,
        "_list_github_closing_issues",
        lambda _event: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    updated = handler._apply_issue_links(
        event=event,
        target=MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror"),
        mirror=MagicMock(),
        record=record,
    )
    assert updated.linked_github_issues == [715]


def test_apply_issue_links_removes_when_github_unlinks(tmp_path: Path, monkeypatch) -> None:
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
        linked_gitcode_issues=[20, 19],
        linked_issue_pairs=[(10, 20), (11, 19)],
    )
    from bot1_pr_mirror.models.events import PullRequestEvent
    from shared.config.mirror_map import MirrorTarget

    event = PullRequestEvent(
        action="edited",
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
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    mirror = MagicMock()
    mirror.ensure_issue_links.return_value = [19]

    monkeypatch.setattr(handler, "_list_github_closing_issues", lambda _event: [11])
    monkeypatch.setattr(
        handler,
        "_plan_mirror_issue_links",
        lambda *args, **kwargs: __import__(
            "bot1_pr_mirror.issue_links", fromlist=["IssueLinkPlan"]
        ).IssueLinkPlan(mapped=[(11, 19)], pending_github=[]),
    )

    updated = handler._apply_issue_links(
        event=event, target=target, mirror=mirror, record=record
    )

    mirror.ensure_issue_links.assert_called_once_with(42, [19])
    assert updated.linked_gitcode_issues == [19]
    assert updated.linked_issue_pairs == [(11, 19)]
