"""Active mirror issue-link reconcile (sidebar links without webhook)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.issue_links import (
    GitCodeIssueLinkSet,
    render_related_issues_block,
)
from bot1_pr_mirror.models.state import IssueLinkPair, MirrorSyncRecord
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


def _serve_poller(
    config: Bot1Config,
    store: JsonFileStateStore,
    handler: MagicMock,
) -> PendingMirrorPoller:
    """Serve-mode poller that never hits real GitHub for cleanup/labels."""
    scanner = MagicMock()
    scanner.cleanup_closed_active_syncs.return_value = []
    poller = PendingMirrorPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: handler,
        scanner=scanner,
        github_scan=False,
    )
    # Active-sync conflicted-label sync uses a real GitHub client otherwise.
    poller._sync_conflicted_labels_for_synced_prs = lambda *_a, **_k: None  # type: ignore[method-assign]
    return poller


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
    handler.reconcile_issue_links.return_value = record

    poller = _serve_poller(config, store, handler)
    poller.run_once(log_waiting=False)

    handler.reconcile_issue_links.assert_called_once()
    called = handler.reconcile_issue_links.call_args.args[0]
    assert called.state_key == "acme/demo#123"
    assert called.pending_github_issue_links == []

    handler.apply_reverse_issue_links.assert_not_called()


def test_poller_never_runs_reverse_when_reconcile_fails(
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
    poller = _serve_poller(config, store, handler)
    poller.run_once(log_waiting=False)

    handler.reconcile_issue_links.assert_called_once_with(record)
    handler.apply_reverse_issue_links.assert_not_called()


def test_reconcile_uses_graphql_only_for_github_native_and_tracks_snapshot(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Reconcile must not union body Fixes into native (masks UI unlink)."""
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
        known_pairs=[IssueLinkPair(9, 90)],
        last_github_native_issues=[9],
    )
    store.upsert_sync(record)
    handler = PREventHandler(config, store)
    github = MagicMock()
    github.get_pull_request.return_value = {"body": "Fixes #9"}
    github.fetch_closing_issue_numbers_graphql.return_value = []
    github.ensure_related_issues_block.return_value = ([], None)
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet([], []),
        "",
    )
    mirror.ensure_related_issues_block.return_value = ([], None)
    captured: dict = {}

    def _capture_plan(**kwargs):
        captured.update(kwargs)
        from bot1_pr_mirror.issue_links import IssueLinkReconcilePlan

        return IssueLinkReconcilePlan(
            desired_pairs=[],
            known_pairs=[],
            tombstones=[],
            pending=[],
        )

    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.plan_issue_link_reconcile",
        _capture_plan,
    )

    updated = handler.reconcile_issue_links(record)

    github.fetch_closing_issue_numbers_graphql.assert_called_once_with(
        "acme",
        "demo",
        123,
    )
    github.list_closing_issue_numbers.assert_not_called()
    assert captured["github"].native_github_issues == []
    assert captured["prev_github_native_issues"] == [9]
    assert captured["github_native_observation_ok"] is True
    assert updated.last_github_native_issues == []
    # Reconcile must not backfill Paired lines (create/sync owns that write).
    mirror.ensure_pr_pair_line.assert_not_called()
    github.ensure_pr_pair_line.assert_not_called()


def test_reconcile_skips_native_snapshot_update_when_graphql_fails(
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
        status="active",
        known_pairs=[IssueLinkPair(9, 90)],
        last_github_native_issues=[9],
    )
    store.upsert_sync(record)
    handler = PREventHandler(config, store)
    github = MagicMock()
    github.get_pull_request.return_value = {"body": "Fixes #9"}
    github.fetch_closing_issue_numbers_graphql.return_value = None
    github.ensure_related_issues_block.return_value = ([(9, 90)], "gh-hash")
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet([], []),
        "",
    )
    mirror.ensure_related_issues_block.return_value = ([(9, 90)], "gc-hash")
    captured: dict = {}

    def _capture_plan(**kwargs):
        captured.update(kwargs)
        from bot1_pr_mirror.issue_links import IssueLinkReconcilePlan

        return IssueLinkReconcilePlan(
            desired_pairs=[(9, 90)],
            known_pairs=[(9, 90)],
            tombstones=[],
            pending=[],
        )

    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.plan_issue_link_reconcile",
        _capture_plan,
    )

    updated = handler.reconcile_issue_links(record)

    assert captured["github_native_observation_ok"] is False
    assert updated.last_github_native_issues == [9]


def test_reconcile_preserves_gitcode_managed_pair_without_bot3_mapping(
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
        status="active",
        known_pairs=[IssueLinkPair(github_issue=10, gitcode_issue=20)],
    )
    store.upsert_sync(record)
    gitcode_body = render_related_issues_block(
        side="gitcode",
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        pairs=[(10, 20)],
    )
    from bot1_pr_mirror.issue_links import related_issues_block_hash

    gc_hash = related_issues_block_hash(gitcode_body)
    record.gitcode_managed_block_hash = gc_hash
    store.upsert_sync(record)
    github = MagicMock()
    github.get_pull_request.return_value = {"body": ""}
    github.fetch_closing_issue_numbers_graphql.return_value = []
    github.ensure_related_issues_block.return_value = ([(10, 20)], "new-gh")
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet([], []),
        gitcode_body,
    )
    mirror.ensure_related_issues_block.return_value = ([(10, 20)], "new-gc")
    handler = PREventHandler(config, store)
    captured: dict = {}
    from bot1_pr_mirror.issue_links import (
        plan_issue_link_reconcile as real_plan_issue_link_reconcile,
    )

    def _capture_plan(**kwargs):
        captured["gitcode"] = kwargs["gitcode"]
        return real_plan_issue_link_reconcile(**kwargs)

    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.plan_issue_link_reconcile",
        _capture_plan,
    )

    updated = handler.reconcile_issue_links(record)

    mirror.read_issue_link_observation.assert_called_once_with(42)
    assert captured["gitcode"].native_gitcode_issues == []
    assert captured["gitcode"].managed_issues == [20]
    assert captured["gitcode"].managed_block_hash == related_issues_block_hash(
        gitcode_body
    )
    assert captured["gitcode"].legacy_gitcode_issues == []
    github.ensure_related_issues_block.assert_called_once_with(
        "acme",
        "demo",
        123,
        [(10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
    )
    assert [(p.github_issue, p.gitcode_issue) for p in updated.known_pairs] == [(10, 20)]
    assert updated.pending_issue_links == []


def test_reconcile_gitcode_unlink_does_not_restore_from_github(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config = replace(_config(tmp_path), bot3_state_file=tmp_path / "bot3.json")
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
        known_pairs=[IssueLinkPair(10, 20), IssueLinkPair(11, 21)],
        github_managed_block_hash="old-gh",
        gitcode_managed_block_hash="old-gc",
    )
    store.upsert_sync(record)
    github_body = render_related_issues_block(
        side="github",
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        pairs=[(10, 20), (11, 21)],
    )
    github = MagicMock()
    github.get_pull_request.return_value = {"body": github_body}
    github.fetch_closing_issue_numbers_graphql.return_value = [10, 11]
    github.ensure_related_issues_block.return_value = ([(10, 20)], "new-gh")
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet(
            api_numbers=[20],
            body_managed_numbers=[20],
        ),
        "",
    )
    mirror.ensure_related_issues_block.return_value = ([(10, 20)], "new-gc")
    handler = PREventHandler(config, store)

    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.lookup_gitcode_issue_by_github",
        lambda *a, github_issue_number, **k: MagicMock(
            gitcode_repo="gc-org/demo-mirror",
            gitcode_issue_number={10: 20, 11: 21}[github_issue_number],
        ),
    )
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.lookup_github_issue_by_gitcode",
        lambda *a, gitcode_issue_number, **k: MagicMock(
            github_repo="acme/demo",
            github_issue_number={20: 10, 21: 11}[gitcode_issue_number],
        ),
    )

    updated = handler.reconcile_issue_links(record)

    github.ensure_related_issues_block.assert_called_once_with(
        "acme",
        "demo",
        123,
        [(10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
    )
    mirror.ensure_related_issues_block.assert_called_once_with(
        42,
        [(10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
    )
    assert [(p.github_issue, p.gitcode_issue) for p in updated.known_pairs] == [(10, 20)]
    assert [(t.github_issue, t.gitcode_issue, t.removed_by) for t in updated.tombstones] == [
        (11, 21, "gitcode")
    ]


def test_reconcile_gitcode_unlink_with_echoed_managed_block_still_present(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Steady-state acceptance (does not cheat with an empty GitCode body):
    Bot1's fenced block on GitCode still lists both known pairs and its hash
    matches the last hash Bot1 wrote (an untouched echo), but the GitCode
    native issues API only reports 20 — 21 was unlinked via the GitCode UI.
    GitHub still natively lists both 10 and 11. The native-side absence must
    still tombstone (11, 21) as removed_by=gitcode."""
    config = replace(_config(tmp_path), bot3_state_file=tmp_path / "bot3.json")
    store = JsonFileStateStore(config.state_file)
    gitcode_body = render_related_issues_block(
        side="gitcode",
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        pairs=[(10, 20), (11, 21)],
    )
    from bot1_pr_mirror.issue_links import related_issues_block_hash

    gitcode_hash = related_issues_block_hash(gitcode_body)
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
        known_pairs=[IssueLinkPair(10, 20), IssueLinkPair(11, 21)],
        github_managed_block_hash="old-gh",
        gitcode_managed_block_hash=gitcode_hash,
    )
    store.upsert_sync(record)
    github_body = render_related_issues_block(
        side="github",
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
        pairs=[(10, 20), (11, 21)],
    )
    github = MagicMock()
    github.get_pull_request.return_value = {"body": github_body}
    github.fetch_closing_issue_numbers_graphql.return_value = [10, 11]
    github.ensure_related_issues_block.return_value = ([(10, 20)], "new-gh")
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet(
            api_numbers=[20],
            body_managed_numbers=[20, 21],
        ),
        # Realistic steady state: Bot1's fence is still on the body (not empty).
        gitcode_body,
    )
    mirror.ensure_related_issues_block.return_value = ([(10, 20)], "new-gc")
    handler = PREventHandler(config, store)

    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.lookup_gitcode_issue_by_github",
        lambda *a, github_issue_number, **k: MagicMock(
            gitcode_repo="gc-org/demo-mirror",
            gitcode_issue_number={10: 20, 11: 21}[github_issue_number],
        ),
    )
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.lookup_github_issue_by_gitcode",
        lambda *a, gitcode_issue_number, **k: MagicMock(
            github_repo="acme/demo",
            github_issue_number={20: 10, 21: 11}[gitcode_issue_number],
        ),
    )

    updated = handler.reconcile_issue_links(record)

    github.ensure_related_issues_block.assert_called_once_with(
        "acme",
        "demo",
        123,
        [(10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
    )
    mirror.ensure_related_issues_block.assert_called_once_with(
        42,
        [(10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc-org",
        gitcode_repo="demo-mirror",
    )
    assert [(p.github_issue, p.gitcode_issue) for p in updated.known_pairs] == [(10, 20)]
    assert [(t.github_issue, t.gitcode_issue, t.removed_by) for t in updated.tombstones] == [
        (11, 21, "gitcode")
    ]


def test_reconcile_updates_only_successful_side_hash_and_keeps_known_pairs(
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
        known_pairs=[IssueLinkPair(10, 20)],
        github_managed_block_hash="old-gh",
        gitcode_managed_block_hash="old-gc",
    )
    store.upsert_sync(record)
    handler = PREventHandler(config, store)
    github = MagicMock()
    github.get_pull_request.return_value = {"body": ""}
    github.fetch_closing_issue_numbers_graphql.return_value = []
    github.ensure_related_issues_block.return_value = None
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.return_value = (
        GitCodeIssueLinkSet([], []),
        "",
    )
    mirror.ensure_related_issues_block.return_value = ([], None)
    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)

    updated = handler.reconcile_issue_links(record)

    assert updated.github_managed_block_hash == "old-gh"
    assert updated.gitcode_managed_block_hash is None
    assert [(p.github_issue, p.gitcode_issue) for p in updated.known_pairs] == [(10, 20)]
    assert updated.tombstones == []
    assert updated.pending_issue_links == []
    saved = store.get_sync("acme/demo#123")
    assert saved is not None
    assert saved.github_managed_block_hash == "old-gh"
    assert saved.gitcode_managed_block_hash is None


def test_poller_skips_issue_link_reconcile_within_interval(tmp_path: Path) -> None:
    config = replace(_config(tmp_path), issue_link_reconcile_interval_seconds=600)
    store = JsonFileStateStore(config.state_file)
    store.upsert_sync(
        MirrorSyncRecord(
            state_key="acme/demo#123",
            github_pr=123,
            github_repo="acme/demo",
            mirror_branch="github-pr-123",
            base_branch="main",
            gitcode_owner="gc-org",
            gitcode_repo="demo-mirror",
            gitcode_pr_number=42,
            status="active",
        )
    )
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.reconcile_issue_links.return_value = store.get_sync("acme/demo#123")
    poller = _serve_poller(config, store, handler)

    poller.run_once(log_waiting=False)
    poller.run_once(log_waiting=False)

    assert handler.reconcile_issue_links.call_count == 1


def test_poller_issue_link_reconcile_respects_batch_and_round_robin(
    tmp_path: Path,
) -> None:
    config = replace(
        _config(tmp_path),
        issue_link_reconcile_interval_seconds=0,
        issue_link_reconcile_batch_size=2,
    )
    store = JsonFileStateStore(config.state_file)
    for number in (1, 2, 3):
        store.upsert_sync(
            MirrorSyncRecord(
                state_key=f"acme/demo#{number}",
                github_pr=number,
                github_repo="acme/demo",
                mirror_branch=f"github-pr-{number}",
                base_branch="main",
                gitcode_owner="gc-org",
                gitcode_repo="demo-mirror",
                gitcode_pr_number=40 + number,
                status="active",
            )
        )
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.reconcile_issue_links.side_effect = lambda record: record
    poller = _serve_poller(config, store, handler)

    poller.run_once(log_waiting=False)
    first = [call.args[0].state_key for call in handler.reconcile_issue_links.call_args_list]
    handler.reconcile_issue_links.reset_mock()
    poller.run_once(log_waiting=False)
    second = [call.args[0].state_key for call in handler.reconcile_issue_links.call_args_list]

    assert first == ["acme/demo#1", "acme/demo#2"]
    assert second == ["acme/demo#3", "acme/demo#1"]


def test_poller_backs_off_issue_link_reconcile_on_gitcode_429(tmp_path: Path) -> None:
    from gitcode_api._exceptions import GitCodeAPIError

    config = replace(
        _config(tmp_path),
        issue_link_reconcile_interval_seconds=0,
        issue_link_reconcile_batch_size=10,
        issue_link_reconcile_429_backoff_seconds=3600,
    )
    store = JsonFileStateStore(config.state_file)
    for number in (1, 2):
        store.upsert_sync(
            MirrorSyncRecord(
                state_key=f"acme/demo#{number}",
                github_pr=number,
                github_repo="acme/demo",
                mirror_branch=f"github-pr-{number}",
                base_branch="main",
                gitcode_owner="gc-org",
                gitcode_repo="demo-mirror",
                gitcode_pr_number=40 + number,
                status="active",
            )
        )
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.reconcile_issue_links.side_effect = GitCodeAPIError(
        '{"error_code":429,"error_message":"too large"}',
        status_code=429,
    )
    poller = _serve_poller(config, store, handler)

    poller.run_once(log_waiting=False)
    assert handler.reconcile_issue_links.call_count == 1
    handler.reconcile_issue_links.reset_mock()
    poller.run_once(log_waiting=False)
    handler.reconcile_issue_links.assert_not_called()


def test_reconcile_reraises_gitcode_rate_limit(tmp_path: Path, monkeypatch) -> None:
    from gitcode_api._exceptions import GitCodeAPIError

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
    )
    store.upsert_sync(record)
    handler = PREventHandler(config, store)
    github = MagicMock()
    github.get_pull_request.return_value = {"body": ""}
    github.fetch_closing_issue_numbers_graphql.return_value = []
    github.__enter__.return_value = github
    github.__exit__.return_value = None
    mirror = MagicMock()
    mirror.read_issue_link_observation.side_effect = GitCodeAPIError(
        "too large",
        status_code=429,
    )
    monkeypatch.setattr("bot1_pr_mirror.handler.GitHubPRClient", lambda *a, **k: github)
    monkeypatch.setattr(
        "bot1_pr_mirror.handler.call_github_with_retry",
        lambda _config, fn, **kwargs: fn("token"),
    )
    monkeypatch.setattr(handler, "_mirror_service", lambda _target: mirror)

    try:
        handler.reconcile_issue_links(record)
        assert False, "expected GitCodeAPIError"
    except GitCodeAPIError as exc:
        assert exc.status_code == 429


def test_post_sync_reconcile_swallows_rate_limit(tmp_path: Path) -> None:
    from gitcode_api._exceptions import GitCodeAPIError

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
    )
    handler = PREventHandler(config, store)
    handler.reconcile_issue_links = MagicMock(
        side_effect=GitCodeAPIError("too large", status_code=429)
    )
    handler._reconcile_issue_links_after_sync(record)
    handler.reconcile_issue_links.assert_called_once_with(record)
