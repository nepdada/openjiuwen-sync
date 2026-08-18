"""Tests for Bot4 processor create/update path."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from bot4_pr_sync.config import Bot4Config
from bot4_pr_sync.events import OpenPrEvent
from bot4_pr_sync.mr_details import GitCodeMrDetails
from bot4_pr_sync.processor import PrSyncProcessor
from bot4_pr_sync.state import PrMapping, StateStore
from shared.backport_pr import BACKPORT_TITLE_MARKER
from shared.bot4_pr_sync import format_bot4_meta
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases
from shared.github_app import GitHubAppCredentials


def _config(tmp_path: Path, *, aliases: str = "") -> Bot4Config:
    entries = {
        "openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync"),
    }
    return Bot4Config(
        github_app=GitHubAppCredentials(
            app_id="1",
            private_key_pem="dummy",
            installation_id="1",
            account_login="openJiuwen-ai",
        ),
        github_fork_token="fork-token",
        gitcode_token="gc-token",
        mirror_map=MirrorMap(
            entries=entries,
            github_fork_repos={"openJiuwen-ai/test-sync": "openjiuwenai/test-sync"},
            aliases=build_repo_aliases(entries=entries, default=None, raw=aliases),
        ),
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
        api_retry_attempts=1,
        api_timeout_seconds=5,
        github_fork_token_configured=True,
    )


def _renamed_config(tmp_path: Path) -> Bot4Config:
    return _config(
        tmp_path,
        aliases=(
            "openJiuwen-ai/old-sync=openJiuwen-ai/test-sync "
            "openJiuwen/old-sync=openJiuwen/test-sync"
        ),
    )


def _event(**overrides: object) -> OpenPrEvent:
    base = dict(
        delivery_id="d1",
        action="open",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        merge_request_id=9,
        state="opened",
        source_branch="feat/x",
        target_branch="main",
        head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        title="Hello",
        description="body text",
        labels=("openJiuwen-cla/yes",),
        pr_lookup_numbers=(9,),
    )
    base.update(overrides)
    return OpenPrEvent(**base)  # type: ignore[arg-type]


def _pull(**overrides: object) -> SimpleNamespace:
    base = dict(
        iid=9,
        number=9,
        title="Hello",
        description="body text",
        source_branch="feat/x",
        target_branch="main",
        state="opened",
        head={"sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "ref": "feat/x"},
        labels=[{"name": "openJiuwen-cla/yes"}],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _patch_git(monkeypatch) -> None:
    monkeypatch.setattr(
        "bot4_pr_sync.processor.ensure_github_fork_repo",
        lambda *args, **kwargs: False,
    )
    monkeypatch.setattr(
        "bot4_pr_sync.processor.verify_fork_belongs_to_upstream",
        lambda *args, **kwargs: None,
    )

    class FakeSync:
        def __init__(self, **kwargs):
            pass

        def push_gitcode_ref_to_github_branch(self, **kwargs):
            return "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

    monkeypatch.setattr("bot4_pr_sync.processor.GitCodeToGitHubSync", FakeSync)


def test_mapping_for_upsert_refreshes_updated_at_like_before(tmp_path: Path) -> None:
    """Upsert must bump updated_at; do not copy the cached timestamp."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    old = "2020-01-01T00:00:00+00:00"
    cached = PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=42,
        github_branch="sync/pr-9",
        github_fork_repo="openjiuwenai/test-sync",
        head_sha="oldsha",
        updated_at=old,
        known_pairs=[(1, 2)],
    )
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=MagicMock(),
        github=MagicMock(),
        github_fork=MagicMock(),
    )
    mr = GitCodeMrDetails(
        merge_request_id=9,
        title=f"{BACKPORT_TITLE_MARKER} hello",
        description="body",
        source_branch="feat/x",
        target_branch="main",
        head_sha="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        state="opened",
        labels=("openJiuwen-cla/yes",),
    )
    built = processor._mapping_for_upsert(
        event=_event(),
        mr=mr,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=42,
        branch="sync/pr-9",
        github_fork_repo="openjiuwenai/test-sync",
        head_sha=mr.head_sha,
        cached=cached,
    )
    assert built.updated_at == ""
    assert built.known_pairs == [(1, 2)]
    assert built.backport_pr is True

    store.upsert_mapping(built)
    refreshed = store.get_mapping("openJiuwen/test-sync", 9)
    assert refreshed is not None
    assert refreshed.updated_at
    assert refreshed.updated_at != old
    assert refreshed.known_pairs == [(1, 2)]
    assert refreshed.backport_pr is True
    assert refreshed.head_sha == mr.head_sha


def test_processor_skips_without_cla(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(labels=[])
    gitcode.pulls.list_labels.return_value = []
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=MagicMock(),
        github_fork=MagicMock(),
    )
    action = processor.process(_event(labels=(), delivery_id="d-skip"))
    assert action == "skipped"
    assert store.has_delivery("d-skip") is True


def test_processor_skips_bot1_mirror(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    body = "\n".join(
        [
            "mirror",
            "<!-- bot1-mirror-meta -->",
            "github_pr: 1",
            "github_repo: openJiuwen-ai/test-sync",
            "head_sha: abc",
            "base_branch: main",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(
        description=body,
        labels=[{"name": "openJiuwen-cla/yes"}],
    )
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(_event(description=body, delivery_id="d-bot1"))
    assert action == "skipped"
    github.create_pull_request.assert_not_called()
    assert store.has_delivery("d-bot1") is True


def test_processor_uses_list_labels_for_cla(tmp_path: Path, monkeypatch) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    # pulls.get omits labels; list_labels has CLA yes.
    gitcode.pulls.get.return_value = _pull(labels=[])
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 88
    github.list_issue_labels.return_value = []
    _patch_git(monkeypatch)

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(_event(labels=(), delivery_id="d-labels"))
    assert action == "created"
    gitcode.pulls.list_labels.assert_called()


def test_processor_checks_fork_with_fork_pat_not_app(
    tmp_path: Path, monkeypatch
) -> None:
    """Private fork repos must be probed with GITHUB_FORK_TOKEN, not the App."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull()
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock(name="github-app")
    github_fork = MagicMock(name="github-fork-pat")
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 88
    github.list_issue_labels.return_value = []

    seen: dict[str, object] = {}

    def _ensure(client, *, upstream_repo: str, fork_repo: str) -> bool:
        seen["ensure"] = client
        return False

    def _verify(client, *, upstream_repo: str, fork_repo: str) -> None:
        seen["verify"] = client

    monkeypatch.setattr("bot4_pr_sync.processor.ensure_github_fork_repo", _ensure)
    monkeypatch.setattr(
        "bot4_pr_sync.processor.verify_fork_belongs_to_upstream", _verify
    )

    class FakeSync:
        def __init__(self, **kwargs):
            pass

        def push_gitcode_ref_to_github_branch(self, **kwargs):
            return "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

    monkeypatch.setattr("bot4_pr_sync.processor.GitCodeToGitHubSync", FakeSync)

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    assert processor.process(_event(delivery_id="d-fork-pat")) == "created"
    assert seen["ensure"] is github_fork
    assert seen["verify"] is github_fork
    assert seen["ensure"] is not github


def test_processor_creates_github_pr_with_meta_marker_for_bot1_skip(
    tmp_path: Path, monkeypatch
) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull()
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 77
    github.list_issue_labels.return_value = []
    _patch_git(monkeypatch)

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(_event(delivery_id="d-create"))
    assert action == "created"
    create_body = github.create_pull_request.call_args.kwargs["body"]
    # Marker must be present on create so Bot1 opened webhook skips the PR.
    assert "bot4-pr-sync-meta" in create_body
    assert "github_branch: sync/pr-9" in create_body
    assert "body text" in create_body
    # Paired line appears only after github_pr is known (follow-up update).
    assert "Paired:" not in create_body
    assert "GitCode PR:" not in create_body
    update_body = github.update_pull_request.call_args.kwargs["body"]
    assert "github_pr: 77" in update_body
    assert "github_pr: 0" not in update_body
    assert update_body.startswith(
        "Paired: [GitHub #77](https://github.com/openJiuwen-ai/test-sync/pull/77) "
        "↔ [GitCode !9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)"
    )
    assert "GitCode PR:" not in update_body
    assert store.has_delivery("d-create") is True
    mapping = store.get_mapping("openJiuwen/test-sync", 9)
    assert mapping is not None
    assert mapping.github_pr == 77


def test_processor_reconciles_issue_links_after_create(
    tmp_path: Path, monkeypatch
) -> None:
    from dataclasses import replace

    bot3 = tmp_path / "bot3.json"
    bot3.write_text("{}", encoding="utf-8")
    config = replace(
        _config(tmp_path),
        enable_issue_link_sync=True,
        bot3_state_file=bot3,
    )
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull()
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 77
    github.list_issue_labels.return_value = []
    _patch_git(monkeypatch)
    reconciler = MagicMock()
    reconciler.reconcile.side_effect = lambda m: m

    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=github,
        github_fork=github_fork,
        issue_link_reconciler=reconciler,
    )
    assert processor.process(_event(delivery_id="d-reconcile")) == "created"
    reconciler.reconcile.assert_called_once()
    called = reconciler.reconcile.call_args.args[0]
    assert called.gitcode_repo == "openJiuwen/test-sync"
    assert called.gitcode_mr == 9
    assert called.github_pr == 77


def test_processor_skips_post_sync_reconcile_when_bot3_missing(
    tmp_path: Path, monkeypatch
) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull()
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 77
    github.list_issue_labels.return_value = []
    _patch_git(monkeypatch)
    reconciler = MagicMock()

    processor = PrSyncProcessor(
        config,
        store,
        gitcode=gitcode,
        github=github,
        github_fork=github_fork,
        issue_link_reconciler=reconciler,
    )
    assert processor.process(_event(delivery_id="d-no-bot3")) == "created"
    reconciler.reconcile.assert_not_called()


def test_processor_does_not_mark_delivery_on_push_failure(
    tmp_path: Path, monkeypatch
) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull()
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    monkeypatch.setattr(
        "bot4_pr_sync.processor.ensure_github_fork_repo",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("fork boom")),
    )
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=MagicMock(), github_fork=MagicMock()
    )
    action = processor.process(_event(delivery_id="d-fail"))
    assert action == "skipped"
    assert store.has_delivery("d-fail") is False


def test_processor_skips_already_synced(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    body = f"body text\n\n{meta}"
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body)
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(_event(description=body, delivery_id="d-noop"))
    assert action == "skipped"
    github.create_pull_request.assert_not_called()
    assert store.has_delivery("d-noop") is True


def test_processor_skips_already_synced_after_github_rename(tmp_path: Path) -> None:
    config = _renamed_config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/old-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    body = f"body text\n\n{meta}"
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/old-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body)
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(_event(description=body, delivery_id="d-rename-noop"))
    assert action == "skipped"
    github.create_pull_request.assert_not_called()
    assert store.has_delivery("d-rename-noop") is True


def test_processor_cleanup_closes_github_pr_and_deletes_fork_branch(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            github_fork_repo="openjiuwenai/test-sync",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    github = MagicMock()
    github_fork = MagicMock()
    github.get_pr_state.return_value = "open"
    github_fork.delete_branch.return_value = True

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(
        _event(
            action="close",
            state="closed",
            delivery_id="d-cleanup",
            labels=(),
        )
    )
    assert action == "cleaned"
    github.close_pull_request.assert_called_once_with("openJiuwen-ai/test-sync", 77)
    github_fork.delete_branch.assert_called_once_with(
        "openjiuwenai/test-sync", "sync/pr-9"
    )
    assert store.get_mapping("openJiuwen/test-sync", 9) is None
    assert store.has_delivery("d-cleanup") is True
    gitcode.pulls.get.assert_not_called()


def test_processor_cleanup_resolves_mapping_from_meta(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=88,
        github_branch="sync/pr-9",
    )
    body = f"body text\n\n{meta}"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body, state="closed")
    github = MagicMock()
    github_fork = MagicMock()
    github.get_pr_state.return_value = "open"
    github_fork.delete_branch.return_value = True

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(
        _event(
            action="closed",
            state="closed",
            description=body,
            delivery_id="d-cleanup-meta",
            labels=(),
        )
    )
    assert action == "cleaned"
    github.close_pull_request.assert_called_once_with("openJiuwen-ai/test-sync", 88)
    github_fork.delete_branch.assert_called_once_with(
        "openjiuwenai/test-sync", "sync/pr-9"
    )
    assert store.has_delivery("d-cleanup-meta") is True


def test_processor_cleanup_resolves_mapping_from_meta_after_github_rename(
    tmp_path: Path,
) -> None:
    config = _renamed_config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/old-sync",
        github_pr=88,
        github_branch="sync/pr-9",
    )
    body = f"body text\n\n{meta}"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body, state="closed")
    github = MagicMock()
    github_fork = MagicMock()
    github.get_pr_state.return_value = "open"
    github_fork.delete_branch.return_value = True

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(
        _event(
            action="closed",
            state="closed",
            description=body,
            delivery_id="d-cleanup-meta-rename",
            labels=(),
        )
    )
    assert action == "cleaned"
    github.close_pull_request.assert_called_once_with("openJiuwen-ai/test-sync", 88)
    github_fork.delete_branch.assert_called_once_with(
        "openjiuwenai/test-sync", "sync/pr-9"
    )


def test_processor_cleanup_skips_when_no_mapping(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description="no meta", state="closed")
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(
        _event(action="close", state="closed", delivery_id="d-cleanup-miss", labels=())
    )
    assert action == "skipped"
    github.close_pull_request.assert_not_called()
    assert store.has_delivery("d-cleanup-miss") is True


def test_processor_merge_drops_mapping_without_touching_github(tmp_path: Path) -> None:
    """Merged events tombstone Bot4 state only; Bot0 still owns GitHub merge cleanup."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            github_fork_repo="openjiuwenai/test-sync",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    github = MagicMock()
    github_fork = MagicMock()
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=MagicMock(),
        github=github,
        github_fork=github_fork,
    )
    action = processor.process(
        _event(action="merge", state="merged", delivery_id="d-merge", labels=())
    )
    assert action == "mapping_dropped"
    kept = store.get_mapping("openJiuwen/test-sync", 9)
    assert kept is not None
    assert kept.status == "merged"
    assert kept.github_pr == 77
    assert store.has_delivery("d-merge") is True
    github.close_pull_request.assert_not_called()
    github_fork.delete_branch.assert_not_called()
    github.get_pr_state.assert_not_called()


def test_processor_merge_skips_foreign_repo_without_tombstoning(tmp_path: Path) -> None:
    """Shared state may hold studio mappings; merge webhooks for other repos must not mutate them."""
    from bot4_pr_sync.state import PrMapping

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/jiuwenswarm",
            gitcode_mr=3563,
            github_repo="openJiuwen-ai/jiuwenswarm",
            github_pr=100,
            github_branch="sync/pr-3563",
        )
    )
    processor = PrSyncProcessor(
        config,
        store,
        gitcode=MagicMock(),
        github=MagicMock(),
        github_fork=MagicMock(),
    )
    action = processor.process(
        _event(
            action="merge",
            state="merged",
            delivery_id="d-foreign-merge",
            labels=(),
            gitcode_owner="openJiuwen",
            gitcode_repo="jiuwenswarm",
            merge_request_id=3563,
        )
    )
    assert action == "skipped"
    kept = store.get_mapping("openJiuwen/jiuwenswarm", 3563)
    assert kept is not None
    assert kept.status == "active"
    assert store.has_delivery("d-foreign-merge") is True


def test_processor_ignores_closed_github_pr(tmp_path: Path, monkeypatch) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=55,
        github_branch="sync/pr-9",
    )
    body = f"body text\n\n{meta}"
    new_sha = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(
        description=body,
        head={"sha": new_sha, "ref": "feat/x"},
    )
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.get_pr_state.return_value = "closed"
    github.create_pull_request.return_value = 99
    github.list_issue_labels.return_value = []

    class FakeSync:
        def __init__(self, **kwargs):
            pass

        def push_gitcode_ref_to_github_branch(self, **kwargs):
            return new_sha

    monkeypatch.setattr(
        "bot4_pr_sync.processor.ensure_github_fork_repo",
        lambda *args, **kwargs: False,
    )
    monkeypatch.setattr(
        "bot4_pr_sync.processor.verify_fork_belongs_to_upstream",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr("bot4_pr_sync.processor.GitCodeToGitHubSync", FakeSync)

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(
        _event(description=body, delivery_id="d-closed", head_sha=new_sha)
    )
    assert action == "created"
    github.create_pull_request.assert_called_once()
    create_body = github.create_pull_request.call_args.kwargs["body"]
    assert "body text" in create_body
    assert "bot4-pr-sync-meta" in create_body
    assert "GitCode PR:" not in create_body
    assert "Paired:" not in create_body
    github.get_pr_state.assert_called_with("openJiuwen-ai/test-sync", 55)


def test_processor_edit_same_sha_updates_title_body(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    body = f"edited body with #9\n\n{meta}"
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body, title="Edited title")
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(
        _event(
            action="edited",
            title="Edited title",
            description=body,
            delivery_id="d-edit",
        )
    )
    assert action == "updated"
    github.create_pull_request.assert_not_called()
    github.update_pull_request.assert_called_once()
    kwargs = github.update_pull_request.call_args.kwargs
    assert kwargs["title"] == "Edited title"
    assert kwargs["body"].startswith(
        "Paired: [GitHub #77](https://github.com/openJiuwen-ai/test-sync/pull/77) "
        "↔ [GitCode !9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)"
    )
    assert "#\u200b9" in kwargs["body"]
    assert "bot4-pr-sync-meta" in kwargs["body"]
    assert store.has_delivery("d-edit") is True
    # GitCode side also gets the visible pairing line (+ meta).
    gitcode.pulls.update.assert_called()
    gc_body = gitcode.pulls.update.call_args.kwargs["body"]
    assert (
        "Paired: [GitHub #77](https://github.com/openJiuwen-ai/test-sync/pull/77) "
        "↔ [GitCode !9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)"
    ) in gc_body


def test_processor_update_same_sha_syncs_title_body(tmp_path: Path) -> None:
    """GitCode description edits often arrive as action=update, not edited."""
    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    body = f"updated body text\n\n{meta}"
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body, title="Hello")
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(
        _event(
            action="update",
            title="Hello",
            description=body,
            delivery_id="d-update-body",
        )
    )
    assert action == "updated"
    github.create_pull_request.assert_not_called()
    github.update_pull_request.assert_called_once()
    assert "updated body text" in github.update_pull_request.call_args.kwargs["body"]


def test_processor_update_strips_gitcode_fence_preserves_github_fence(
    tmp_path: Path,
) -> None:
    from shared.issue_links import NEUTRAL_FENCE_MARKERS, render_related_issues_block

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    gc_fence = render_related_issues_block(
        side="gitcode",
        pairs=[(42, 18)],
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )
    gh_fence = render_related_issues_block(side="github", pairs=[(42, 18)])
    body = f"human edit\n\n{gc_fence}\n\n{meta}"
    store.upsert_mapping(
        __import__("bot4_pr_sync.state", fromlist=["PrMapping"]).PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=9,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=77,
            github_branch="sync/pr-9",
            head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=body, title="Hello")
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github.get_pull_request.return_value = {
        "body": f"previous github body\n\n{gh_fence}\n\n{meta}"
    }
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    action = processor.process(
        _event(
            action="update",
            title="Hello",
            description=body,
            delivery_id="d-fence",
        )
    )
    assert action == "updated"
    out = github.update_pull_request.call_args.kwargs["body"]
    assert "human edit" in out
    assert "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)" not in out
    assert "Fixes #42" in out
    assert out.count(NEUTRAL_FENCE_MARKERS.start) == 1
    assert "bot4-pr-sync-meta" in out


def test_processor_create_rewrites_gitcode_issue_links(
    tmp_path: Path, monkeypatch
) -> None:
    bot3 = tmp_path / "bot3-issue-state.json"
    bot3.write_text(
        __import__("json").dumps(
            {
                "issues": {
                    "openJiuwen/test-sync#18": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_issue_number": 18,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_issue_number": 42,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    config = _config(tmp_path)
    object.__setattr__(config, "bot3_state_file", bot3)
    store = StateStore(config.state_file)
    description = "See [#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = _pull(description=description)
    gitcode.pulls.list_labels.return_value = [{"name": "openJiuwen-cla/yes"}]
    github = MagicMock()
    github_fork = MagicMock()
    github.repo_exists.return_value = True
    github_fork.repo_owner_login.return_value = "openjiuwenai"
    github_fork.wait_for_branch_sha.return_value = True
    github.find_pull_request_by_head.return_value = None
    github.create_pull_request.return_value = 70
    github.list_issue_labels.return_value = []
    _patch_git(monkeypatch)

    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=github_fork
    )
    action = processor.process(
        _event(description=description, delivery_id="d-rewrite")
    )
    assert action == "created"
    create_body = github.create_pull_request.call_args.kwargs["body"]
    assert "#42" in create_body
    assert "[#18]" not in create_body


def test_write_gitcode_meta_skips_when_only_block_order_differs(tmp_path: Path) -> None:
    """Related-issues above/below meta must not trigger a GitCode body PATCH."""
    from bot4_pr_sync.mr_details import GitCodeMrDetails

    config = _config(tmp_path)
    store = StateStore(config.state_file)
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=9,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=77,
        github_branch="sync/pr-9",
    )
    related = (
        "<!-- related-issues -->\n"
        "Linked Closing Issues:\n"
        "- [#1](https://gitcode.com/openJiuwen/test-sync/issues/1)\n"
        "<!-- /related-issues -->"
    )
    paired = (
        "Paired: [GitHub #77](https://github.com/openJiuwen-ai/test-sync/pull/77) "
        "↔ [GitCode !9](https://gitcode.com/openJiuwen/test-sync/merge_requests/9)"
    )
    # related above meta — upsert_bot4_meta would move meta to the end
    description = f"{paired}\n\nMR text\n\n{related}\n\n{meta}"
    gitcode = MagicMock()
    github = MagicMock()
    processor = PrSyncProcessor(
        config, store, gitcode=gitcode, github=github, github_fork=MagicMock()
    )
    mr = GitCodeMrDetails(
        merge_request_id=9,
        title="Hello",
        description=description,
        source_branch="feat/x",
        target_branch="main",
        head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        state="opened",
        labels=("openJiuwen-cla/yes",),
        web_url="https://gitcode.com/openJiuwen/test-sync/merge_requests/9",
    )
    processor._write_gitcode_meta(
        event=_event(),
        mr=mr,
        fields={
            "schema_version": "1",
            "source": "gitcode",
            "gitcode_repo": "openJiuwen/test-sync",
            "gitcode_mr": "9",
            "github_repo": "openJiuwen-ai/test-sync",
            "github_pr": "77",
            "github_branch": "sync/pr-9",
        },
    )
    gitcode.pulls.update.assert_not_called()
