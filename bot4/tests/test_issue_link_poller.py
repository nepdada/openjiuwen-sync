"""Bot4 issue-link poller: enable gating + per-mapping reconcile via mr_queue."""

from __future__ import annotations

from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock

from bot4_pr_sync.config import Bot4Config
from bot4_pr_sync.issue_link_poller import IssueLinkPoller
from bot4_pr_sync.state import PrMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.github_app import GitHubAppCredentials


def make_bot4_config(
    tmp_path: Path,
    *,
    enable_issue_link_sync: bool,
    bot3_state_file: Optional[Path],
) -> Bot4Config:
    mirror = MirrorMap(
        entries={"openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync")},
        github_fork_repos={"openJiuwen-ai/test-sync": "openjiuwenai/test-sync"},
    )
    return Bot4Config(
        github_app=GitHubAppCredentials(
            app_id="1",
            private_key_pem="dummy",
            installation_id="1",
            account_login="openJiuwen-ai",
        ),
        github_fork_token="fork-token",
        gitcode_token="gc-token",
        mirror_map=mirror,
        github_clone_url_template="https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
        data_dir=tmp_path,
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        host="127.0.0.1",
        port=8088,
        webhook_secret="",
        branch_prefix="sync/pr-",
        sync_managed_label="sync-managed",
        cla_yes_label="openJiuwen-cla/yes",
        conflicted_label="conflicted",
        force_push=True,
        api_retry_attempts=3,
        api_timeout_seconds=60,
        enable_issue_link_sync=enable_issue_link_sync,
        issue_link_poll_seconds=60,
        bot3_state_file=bot3_state_file,
    )


class _FakeQueue:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def run(self, key, work):
        self.keys.append(key)
        return work()


def _mapping(gitcode_mr: int = 69) -> PrMapping:
    return PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=gitcode_mr,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=80,
        github_branch="sync/pr-69",
    )


def test_poller_skips_when_disabled(tmp_path: Path) -> None:
    config = make_bot4_config(tmp_path, enable_issue_link_sync=False, bot3_state_file=tmp_path / "bot3.json")
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping())
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    poller.start()

    assert poller._thread is not None
    assert poller.poll_once() == 0
    reconciler.reconcile.assert_not_called()
    assert queue.keys == []


def test_poller_skips_when_bot3_state_file_missing(tmp_path: Path) -> None:
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=None)
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping())
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    poller.start()

    assert poller._thread is not None
    assert poller.poll_once() == 0
    reconciler.reconcile.assert_not_called()


def test_poller_skips_when_bot3_state_file_path_missing(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=missing)
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping())
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    poller.start()

    assert poller._thread is not None
    reconciler.reconcile.assert_not_called()
    assert queue.keys == []

    count = poller.poll_once()
    assert count == 0
    reconciler.reconcile.assert_not_called()
    assert queue.keys == []


def test_poll_once_skips_when_disabled(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=False, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping())
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 0
    reconciler.reconcile.assert_not_called()
    assert queue.keys == []


def test_poll_once_runs_reconcile_under_queue(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    mapping = _mapping()
    store.upsert_mapping(mapping)
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = lambda m: m
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 1
    assert queue.keys == ["openJiuwen/test-sync#69"]
    reconciler.reconcile.assert_called_once()
    called_mapping = reconciler.reconcile.call_args.args[0]
    assert called_mapping.gitcode_repo == "openJiuwen/test-sync"
    assert called_mapping.gitcode_mr == 69


def test_poll_once_skips_repos_outside_bot_mirror_map(tmp_path: Path) -> None:
    """Shared PVC may contain studio mappings; poller must only touch BOT_MIRROR_MAP repos."""
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping(69))
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/jiuwenswarm",
            gitcode_mr=3563,
            github_repo="openJiuwen-ai/jiuwenswarm",
            github_pr=100,
            github_branch="sync/pr-3563",
        )
    )
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = lambda m: m
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 1
    assert queue.keys == ["openJiuwen/test-sync#69"]
    reconciler.reconcile.assert_called_once()
    assert reconciler.reconcile.call_args.args[0].gitcode_repo == "openJiuwen/test-sync"


def test_poll_once_skips_reconcile_when_mapping_removed_before_lane_runs(
    tmp_path: Path,
) -> None:
    """A close/cleanup that deletes the mapping before the queued work runs must
    win: the poller must not resurrect the mapping via reconcile()/upsert_mapping.
    """
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    mapping = _mapping()
    store.upsert_mapping(mapping)
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = lambda m: m

    class _RemovingQueue:
        """Simulates a concurrent close-cleanup removing the mapping between
        ``poll_once``'s snapshot and the queued lambda actually running."""

        def __init__(self, store: StateStore) -> None:
            self._store = store

        def run(self, key, work):
            self._store.remove_mapping(mapping.gitcode_repo, mapping.gitcode_mr)
            return work()

    queue = _RemovingQueue(store)

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 1
    reconciler.reconcile.assert_not_called()
    assert store.get_mapping(mapping.gitcode_repo, mapping.gitcode_mr) is None


def test_poll_once_skips_tombstoned_mappings(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping())
    assert store.tombstone_mapping("openJiuwen/test-sync", 69) is True
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 0
    reconciler.reconcile.assert_not_called()
    assert queue.keys == []


def test_poll_once_skips_when_no_mappings(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path)
    store = StateStore(tmp_path / "state.json")
    reconciler = MagicMock()
    queue = _FakeQueue()

    poller = IssueLinkPoller(config, store, reconciler, queue)
    count = poller.poll_once()

    assert count == 0
    reconciler.reconcile.assert_not_called()


def test_poll_once_respects_batch_and_round_robin(tmp_path: Path) -> None:
    from dataclasses import replace

    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = replace(
        make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path),
        issue_link_reconcile_batch_size=2,
    )
    store = StateStore(tmp_path / "state.json")
    for mr in (1, 2, 3):
        store.upsert_mapping(_mapping(gitcode_mr=mr))
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = lambda m: m
    queue = _FakeQueue()
    poller = IssueLinkPoller(config, store, reconciler, queue)

    assert poller.poll_once() == 2
    assert queue.keys == [
        "openJiuwen/test-sync#1",
        "openJiuwen/test-sync#2",
    ]
    queue.keys.clear()
    reconciler.reconcile.reset_mock()

    assert poller.poll_once() == 2
    assert queue.keys == [
        "openJiuwen/test-sync#3",
        "openJiuwen/test-sync#1",
    ]


def test_poll_once_backs_off_on_gitcode_429(tmp_path: Path) -> None:
    from dataclasses import replace

    from gitcode_api._exceptions import GitCodeAPIError

    bot3_path = tmp_path / "bot3.json"
    bot3_path.write_text("{}", encoding="utf-8")
    config = replace(
        make_bot4_config(tmp_path, enable_issue_link_sync=True, bot3_state_file=bot3_path),
        issue_link_reconcile_batch_size=10,
        issue_link_reconcile_429_backoff_seconds=3600,
    )
    store = StateStore(tmp_path / "state.json")
    store.upsert_mapping(_mapping(1))
    store.upsert_mapping(_mapping(2))
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = GitCodeAPIError("too large", status_code=429)
    queue = _FakeQueue()
    poller = IssueLinkPoller(config, store, reconciler, queue)

    assert poller.poll_once() == 1
    assert reconciler.reconcile.call_count == 1
    reconciler.reconcile.reset_mock()
    assert poller.poll_once() == 0
    reconciler.reconcile.assert_not_called()
