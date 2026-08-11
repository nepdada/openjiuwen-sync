"""Tests for pending-queue poller."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.git_sync import GitMirrorSync
from bot1_pr_mirror.handler import PREventHandler
from bot1_pr_mirror.models.events import parse_pull_request_event
from bot1_pr_mirror.models.state import MirrorSyncRecord, PendingPR, ProcessResult
from bot1_pr_mirror.poller import PendingMirrorPoller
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
    )


def _noop_scanner() -> MagicMock:
    scanner = MagicMock()
    scanner.discover.return_value = []
    return scanner


def _pending_from_opened() -> PendingPR:
    payload = (FIXTURES / "pull_request_opened.json").read_text(encoding="utf-8")
    import json

    event = parse_pull_request_event(json.loads(payload), delivery_id="e-open-1")
    assert event is not None
    return PendingPR(
        state_key=event.state_key,
        github_repo=event.github_repo,
        github_pr=event.github_pr,
        head_repo=event.head_repo,
        head_ref=event.head_ref,
        head_sha=event.head_sha,
        base_repo=event.base_repo,
        base_ref=event.base_ref,
        base_sha=event.base_sha,
        pr_title=event.pr_title,
        pr_url=event.pr_url,
        github_user=event.github_user,
        last_action=event.action,
        queued_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def _mock_gitcode_client() -> MagicMock:
    client = MagicMock()
    client.pulls.list.return_value = []
    client.pulls.create.return_value = SimpleNamespace(number=42, iid=42)
    client.pulls.update.return_value = SimpleNamespace(number=42, iid=42)
    client.pulls.request_test.return_value = None
    client.pulls.add_testers.return_value = []
    client.pulls.add_labels.return_value = []
    client.users.me.return_value = SimpleNamespace(login="ci-bot")
    client.branches.get.side_effect = GitCodeAPIError("not found", status_code=404)
    return client


def test_pending_to_event_roundtrip() -> None:
    pending = _pending_from_opened()
    event = pending.to_event()
    assert event.github_pr == pending.github_pr
    assert event.head_sha == pending.head_sha
    assert event.action == pending.last_action
    assert event.delivery_id == ""


def _open_pr_payload() -> dict:
    return {
        "state": "open",
        "mergeable": True,
        "mergeable_state": "clean",
        "head": {"sha": "abc123def4567890abcdef1234567890abcdef12"},
    }


def _mock_open_gate(mock_gate_cls) -> MagicMock:
    gate = mock_gate_cls.return_value.__enter__.return_value
    gate.get_pr.return_value = _open_pr_payload()
    gate.is_pr_open.return_value = True
    gate.has_unsuccessful_cla_status.return_value = False
    gate.has_missing_cla_status.return_value = False
    return gate


def test_run_once_continues_after_mirror_sync_error(tmp_path: Path) -> None:
    """One LFS/push failure must not abort the rest of the pending cycle."""
    from bot1_pr_mirror.git_sync import GitSyncError

    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    first = _pending_from_opened()
    second = replace(
        first,
        state_key="acme/demo#456",
        github_pr=456,
        pr_url="https://github.com/acme/demo/pull/456",
    )
    store.add_pending_pr(first)
    store.add_pending_pr(second)

    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    def _execute_sync(event):
        if event.github_pr == 123:
            raise GitSyncError(
                "git push --force gitcode FETCH_HEAD:refs/heads/github-pr-123 failed: "
                "LFS objects are missing"
            )
        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=False,
            reason="synced",
            head_sha=event.head_sha,
            mirror_branch=f"github-pr-{event.github_pr}",
            gitcode_pr_number=99,
        )

    handler.execute_sync.side_effect = _execute_sync

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ):
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {"ready": True, "reason": "ready"}
        mock_client_cls.return_value.__enter__.return_value.create_issue_comment.return_value = {
            "id": 1
        }
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).run_once(log_waiting=False)

    by_key = {item.state_key: item for item in outcomes}
    assert by_key["acme/demo#123"].status == "waiting"
    assert by_key["acme/demo#123"].reason == "lfs_objects_missing"
    assert by_key["acme/demo#456"].status == "mirrored"
    assert by_key["acme/demo#456"].reason == "synced"
    blocked = store.get_pending_pr("acme/demo#123")
    assert blocked is not None
    assert blocked.mirror_block_reason == "lfs_objects_missing"
    assert blocked.blocked_head_sha == first.head_sha
    assert blocked.lfs_warning_posted is True
    assert store.get_pending_pr("acme/demo#456") is None


def test_lfs_block_skips_same_sha_without_reposting_warning(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    pending = replace(
        _pending_from_opened(),
        mirror_block_reason="lfs_objects_missing",
        blocked_head_sha="abc123def4567890abcdef1234567890abcdef12",
        head_sha="abc123def4567890abcdef1234567890abcdef12",
        lfs_warning_posted=True,
    )
    store.add_pending_pr(pending)
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ):
        gate = _mock_open_gate(mock_gate_cls)
        gate.get_pr.return_value = {
            "state": "open",
            "mergeable": True,
            "mergeable_state": "clean",
            "head": {"sha": "abc123def4567890abcdef1234567890abcdef12"},
            "user": {"login": "octocat"},
        }
        gate.is_ready_for_mirror.return_value = {"ready": True, "reason": "ready"}
        client = mock_client_cls.return_value.__enter__.return_value
        outcome = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    assert outcome is not None
    assert outcome.status == "waiting"
    assert outcome.reason == "lfs_objects_missing"
    handler.execute_sync.assert_not_called()
    client.create_issue_comment.assert_not_called()


def test_lfs_block_clears_when_head_sha_changes(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    pending = replace(
        _pending_from_opened(),
        mirror_block_reason="lfs_objects_missing",
        blocked_head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        lfs_warning_posted=True,
    )
    store.add_pending_pr(pending)
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.execute_sync.return_value = ProcessResult(
        action="synchronize",
        state_key="acme/demo#123",
        skipped=False,
        reason="synced",
        head_sha="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        mirror_branch="github-pr-123",
        gitcode_pr_number=42,
    )

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ):
        gate = _mock_open_gate(mock_gate_cls)
        gate.get_pr.return_value = {
            "state": "open",
            "mergeable": True,
            "mergeable_state": "clean",
            "head": {"sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
            "user": {"login": "octocat"},
        }
        gate.is_ready_for_mirror.return_value = {"ready": True, "reason": "ready"}
        outcome = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    assert outcome is not None
    assert outcome.status == "mirrored"
    handler.execute_sync.assert_called_once()
    assert store.get_pending_pr("acme/demo#123") is None


def test_process_state_key_isolates_mirror_sync_error(tmp_path: Path) -> None:
    from bot1_pr_mirror.git_sync import GitSyncError

    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.execute_sync.side_effect = GitSyncError("network reset")

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {"ready": True, "reason": "ready"}
        outcome = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    assert outcome is not None
    assert outcome.status == "waiting"
    assert outcome.reason == "mirror_sync_error"
    assert store.get_pending_pr("acme/demo#123") is not None


def test_process_state_key_runs_gate_for_one_pending(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = False
        outcome = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    assert outcome is not None
    assert outcome.status == "waiting"
    assert outcome.reason == "cla_not_signed"
    handler.execute_sync.assert_not_called()


def test_poller_posts_cla_guidance_once_when_cla_status_unsuccessful(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ):
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = True
        client = mock_client_cls.return_value.__enter__.return_value
        client.create_issue_comment.return_value = {"id": 1}

        poller = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        )
        first = poller.process_state_key("acme/demo#123")
        second = poller.process_state_key("acme/demo#123")

    assert first is not None and first.status == "waiting"
    assert second is not None and second.status == "waiting"
    assert client.create_issue_comment.call_count == 1
    body = client.create_issue_comment.call_args.kwargs["body"]
    assert "<!-- bot1-cla-guidance -->" in body
    assert "@octocat" in body
    pending = store.get_pending_pr("acme/demo#123")
    assert pending is not None
    assert pending.cla_guidance_posted is True


def test_poller_skips_cla_guidance_when_cla_status_missing(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ), patch(
        "bot1_pr_mirror.poller.request_cla_assistant_recheck",
    ):
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = False
        gate.has_missing_cla_status.return_value = True
        client = mock_client_cls.return_value.__enter__.return_value

        PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    client.create_issue_comment.assert_not_called()
    pending = store.get_pending_pr("acme/demo#123")
    assert pending is not None
    assert pending.cla_guidance_posted is False


def test_poller_requests_cla_recheck_once_when_cla_status_missing(
    tmp_path: Path,
) -> None:
    from shared.utils.sha import normalize_sha

    config = replace(_config(tmp_path), cla_recheck_after_seconds=0)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ), patch(
        "bot1_pr_mirror.poller.request_cla_assistant_recheck",
    ) as mock_recheck:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = False
        gate.has_missing_cla_status.return_value = True

        poller = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        )
        first = poller.process_state_key("acme/demo#123")
        second = poller.process_state_key("acme/demo#123")

    assert first is not None and first.status == "waiting"
    assert second is not None and second.status == "waiting"
    assert mock_recheck.call_count == 1
    mock_recheck.assert_called_once_with("acme", "demo", 123, timeout=60.0)
    pending = store.get_pending_pr("acme/demo#123")
    assert pending is not None
    assert pending.cla_recheck_head_sha == normalize_sha(pending.head_sha)


def test_poller_skips_cla_recheck_when_too_young(tmp_path: Path) -> None:
    config = replace(_config(tmp_path), cla_recheck_after_seconds=3600)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ), patch(
        "bot1_pr_mirror.poller.request_cla_assistant_recheck",
    ) as mock_recheck:
        gate = _mock_open_gate(mock_gate_cls)
        gate.get_pr.return_value = {
            **_open_pr_payload(),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = False
        gate.has_missing_cla_status.return_value = True

        PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    mock_recheck.assert_not_called()


def test_poller_skips_cla_recheck_when_cla_status_present(tmp_path: Path) -> None:
    config = replace(_config(tmp_path), cla_recheck_after_seconds=0)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.call_github_with_retry",
        side_effect=lambda _cfg, fn, **_kw: fn("gh-test"),
    ), patch(
        "bot1_pr_mirror.poller.request_cla_assistant_recheck",
    ) as mock_recheck:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "cla_not_signed",
        }
        gate.has_unsuccessful_cla_status.return_value = True
        gate.has_missing_cla_status.return_value = False

        PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).process_state_key("acme/demo#123")

    mock_recheck.assert_not_called()


def test_retry_loop_skips_waiting_log_lines(tmp_path: Path, capsys) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "checks_not_green",
        }
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
            github_scan=False,
        ).run_once(log_waiting=False)

    assert outcomes[0].status == "waiting"
    captured = capsys.readouterr()
    assert "waiting: checks_not_green" not in captured.out


def test_poller_waits_when_gate_not_ready(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "checks_not_green",
        }
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    assert len(outcomes) == 1
    assert outcomes[0].status == "waiting"
    assert outcomes[0].reason == "checks_not_green"
    handler.execute_sync.assert_not_called()
    assert store.get_pending_pr("acme/demo#123") is not None


def test_poller_mirrors_when_ready_and_removes_pending(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    gitcode = _mock_gitcode_client()
    handler = PREventHandler(config, store, git_sync=MagicMock(spec=GitMirrorSync), gitcode_client=gitcode)

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": True,
            "reason": "ready",
        }
        with patch("bot1_pr_mirror.handler.GitHubPRGate") as handler_gate_cls:
            handler_gate_cls.return_value.__enter__.return_value.is_ready_for_mirror.return_value = {
                "ready": True,
                "reason": "ready",
            }
            with patch("bot1_pr_mirror.handler.GitHubPRClient") as mock_github_cls:
                mock_github_cls.return_value.__enter__.return_value.mark_ci_running.return_value = None
                outcomes = PendingMirrorPoller(
                    config,
                    store_factory=lambda: store,
                    handler_factory=lambda: handler,
                    scanner=_noop_scanner(),
                ).run_once()

    assert len(outcomes) == 1
    assert outcomes[0].status == "mirrored"
    assert outcomes[0].reason == "synced"
    assert store.get_pending_pr("acme/demo#123") is None
    gitcode.pulls.create.assert_called_once()


def test_poller_skips_unmapped_repo(tmp_path: Path) -> None:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(entries={"other/repo": target}, default=None),
    )
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())

    outcomes = PendingMirrorPoller(
        config, store_factory=lambda: store, scanner=_noop_scanner()
    ).run_once()

    assert outcomes[0].status == "skipped"
    assert outcomes[0].reason == "unmapped_github_repo"


def test_poller_removes_pending_when_pr_not_open(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = mock_gate_cls.return_value.__enter__.return_value
        gate.get_pr.return_value = {"state": "closed"}
        gate.is_pr_open.return_value = False
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    assert outcomes[0].status == "removed"
    assert outcomes[0].reason == "pr_not_open"
    handler.execute_sync.assert_not_called()
    assert store.get_pending_pr("acme/demo#123") is None


def test_poller_removes_pending_when_pr_not_found(tmp_path: Path) -> None:
    import httpx

    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    request = httpx.Request("GET", "https://api.github.com/repos/acme/demo/pulls/123")
    response = httpx.Response(404, request=request)

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = mock_gate_cls.return_value.__enter__.return_value
        gate.get_pr.side_effect = httpx.HTTPStatusError(
            "not found",
            request=request,
            response=response,
        )
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    assert outcomes[0].status == "removed"
    assert outcomes[0].reason == "pr_not_found"
    assert store.get_pending_pr("acme/demo#123") is None


def test_poller_waits_on_github_transient_error(tmp_path: Path) -> None:
    import httpx

    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    request = httpx.Request("GET", "https://api.github.com/repos/acme/demo/pulls/123")
    response = httpx.Response(502, request=request)

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls:
        gate = mock_gate_cls.return_value.__enter__.return_value
        gate.get_pr.side_effect = httpx.HTTPStatusError(
            "bad gateway",
            request=request,
            response=response,
        )
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    assert outcomes[0].status == "waiting"
    assert outcomes[0].reason == "github_api_transient"
    assert store.get_pending_pr("acme/demo#123") is not None


def test_poller_syncs_conflicted_label_for_pending_pr(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    store.add_pending_pr(_pending_from_opened())
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {
            "ready": False,
            "reason": "checks_not_green",
        }
        gate.get_pr.return_value = {
            **_open_pr_payload(),
            "mergeable_state": "dirty",
            "labels": [],
        }
        github = mock_client_cls.return_value.__enter__.return_value
        github.sync_conflicted_label.return_value = "added"
        PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    github.sync_conflicted_label.assert_called_once()


def test_poller_syncs_conflicted_label_for_active_sync_without_pending(tmp_path: Path) -> None:
    config = _config(tmp_path)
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
            status="active",
        )
    )

    with patch("bot1_pr_mirror.poller.GitHubPRClient") as mock_client_cls:
        github = mock_client_cls.return_value.__enter__.return_value
        github.get_pull_request.return_value = {
            "state": "open",
            "mergeable_state": "dirty",
            "labels": [],
        }
        github.sync_conflicted_label.return_value = "added"
        outcomes = PendingMirrorPoller(
        config, store_factory=lambda: store, scanner=_noop_scanner()
    ).run_once()

    assert outcomes == []
    github.get_pull_request.assert_called_once_with("acme", "demo", 123)
    github.sync_conflicted_label.assert_called_once()


def test_poller_skips_conflicted_label_maintenance_for_just_mirrored_pr(
    tmp_path: Path,
) -> None:
    """Successful mirror already syncs conflicted in pending; do not re-GET."""
    config = _config(tmp_path)
    store = JsonFileStateStore(config.state_file)
    pending = _pending_from_opened()
    store.add_pending_pr(pending)
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None

    def _execute_and_activate(event):
        store.upsert_sync(
            MirrorSyncRecord(
                state_key=pending.state_key,
                github_pr=pending.github_pr,
                github_repo=pending.github_repo,
                mirror_branch="github-pr-123",
                base_branch="main",
                gitcode_owner="gc-org",
                gitcode_repo="demo-mirror",
                status="active",
            )
        )
        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=False,
            reason="synced",
            head_sha=event.head_sha,
            mirror_branch=f"github-pr-{event.github_pr}",
            gitcode_pr_number=42,
        )

    handler.execute_sync.side_effect = _execute_and_activate

    with patch("bot1_pr_mirror.poller.GitHubPRGate") as mock_gate_cls, patch(
        "bot1_pr_mirror.poller.GitHubPRClient"
    ) as mock_client_cls:
        gate = _mock_open_gate(mock_gate_cls)
        gate.is_ready_for_mirror.return_value = {"ready": True, "reason": "ready"}
        gate.get_pr.return_value = {
            **_open_pr_payload(),
            "mergeable_state": "clean",
            "labels": [],
        }
        github = mock_client_cls.return_value.__enter__.return_value
        github.sync_conflicted_label.return_value = "none"
        outcomes = PendingMirrorPoller(
            config,
            store_factory=lambda: store,
            handler_factory=lambda: handler,
            scanner=_noop_scanner(),
        ).run_once()

    assert len(outcomes) == 1
    assert outcomes[0].status == "mirrored"
    assert store.get_pending_pr(pending.state_key) is None
    assert store.get_sync(pending.state_key) is not None
    # Pending path syncs once with the gate PR; maintenance must not re-fetch.
    github.sync_conflicted_label.assert_called_once()
    github.get_pull_request.assert_not_called()


def test_serve_poller_cleans_closed_active_syncs(tmp_path: Path) -> None:
    config = replace(
        _config(tmp_path),
        active_sync_cleanup_interval_seconds=0,
        active_sync_cleanup_batch_size=20,
    )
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
            status="active",
            gitcode_pr_number=42,
        )
    )
    handler = MagicMock(spec=PREventHandler)
    handler.__enter__.return_value = handler
    handler.__exit__.return_value = None
    handler.handle.return_value = ProcessResult(
        action="closed",
        state_key="acme/demo#123",
        skipped=False,
        reason="cleaned",
    )

    def _mark_cleaned(event):
        record = store.get_sync(event.state_key)
        assert record is not None
        record.status = "cleaned"
        store.upsert_sync(record)
        return ProcessResult(
            action="closed",
            state_key=event.state_key,
            skipped=False,
            reason="cleaned",
        )

    handler.handle.side_effect = _mark_cleaned

    mock_client = MagicMock()
    mock_client.__enter__ = MagicMock(return_value=mock_client)
    mock_client.__exit__ = MagicMock(return_value=False)
    # 404 path builds a synthetic closed event without needing a full PR payload.
    import httpx

    response = MagicMock()
    response.status_code = 404
    mock_client.get_pull_request.side_effect = httpx.HTTPStatusError(
        "not found",
        request=MagicMock(),
        response=response,
    )

    from bot1_pr_mirror.github_scanner import GitHubPRScanner

    scanner = GitHubPRScanner(config, client_factory=lambda _token: mock_client)
    outcomes = PendingMirrorPoller(
        config,
        store_factory=lambda: store,
        handler_factory=lambda: handler,
        scanner=scanner,
        github_scan=False,
    ).run_once(log_waiting=False)

    assert any(item.reason == "cleaned" for item in outcomes)
    record = store.get_sync("acme/demo#123")
    assert record is not None
    assert record.status == "cleaned"
    handler.handle.assert_called_once()


def test_serve_poller_skips_active_sync_cleanup_within_interval(tmp_path: Path) -> None:
    config = replace(
        _config(tmp_path),
        active_sync_cleanup_interval_seconds=600,
    )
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
            status="active",
        )
    )
    scanner = MagicMock()
    scanner.discover.return_value = []
    scanner.cleanup_closed_active_syncs.return_value = []

    poller = PendingMirrorPoller(
        config,
        store_factory=lambda: store,
        scanner=scanner,
        github_scan=False,
    )
    poller._active_sync_cleanup_last_at = time.time()
    poller.run_once(log_waiting=False)
    scanner.cleanup_closed_active_syncs.assert_not_called()
