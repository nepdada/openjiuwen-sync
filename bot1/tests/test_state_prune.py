"""Tests for bot1 state prune."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.models.state import PendingPR
from bot1_pr_mirror.state import JsonFileStateStore
from bot1_pr_mirror.state_prune import is_orphan_pending, prune_bot1_state
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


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


def _seed_state(
    path: Path,
    *,
    syncs: dict | None = None,
    deliveries: dict | None = None,
    pending_prs: dict | None = None,
) -> None:
    payload = {
        "version": 1,
        "deliveries": deliveries or {},
        "syncs": syncs or {},
        "pending_prs": pending_prs or {},
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def test_prune_removes_old_cleaned_syncs_and_deliveries(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _seed_state(
        config.state_file,
        syncs={
            "acme/demo#1": {
                "state_key": "acme/demo#1",
                "github_pr": 1,
                "github_repo": "acme/demo",
                "mirror_branch": "github-pr-1",
                "base_branch": "main",
                "gitcode_owner": "gc-org",
                "gitcode_repo": "demo-mirror",
                "status": "cleaned",
                "last_sync_at": _utc_days_ago(6),
                "snapshots": [],
                "bot2": {"writeback_status": "pending", "extra": {}},
            },
            "acme/demo#2": {
                "state_key": "acme/demo#2",
                "github_pr": 2,
                "github_repo": "acme/demo",
                "mirror_branch": "github-pr-2",
                "base_branch": "main",
                "gitcode_owner": "gc-org",
                "gitcode_repo": "demo-mirror",
                "status": "cleaned",
                "last_sync_at": _utc_days_ago(2),
                "snapshots": [],
                "bot2": {"writeback_status": "pending", "extra": {}},
            },
            "acme/demo#3": {
                "state_key": "acme/demo#3",
                "github_pr": 3,
                "github_repo": "acme/demo",
                "mirror_branch": "github-pr-3",
                "base_branch": "main",
                "gitcode_owner": "gc-org",
                "gitcode_repo": "demo-mirror",
                "status": "active",
                "last_sync_at": _utc_days_ago(10),
                "snapshots": [],
                "bot2": {"writeback_status": "pending", "extra": {}},
            },
        },
        deliveries={
            "old-delivery": {
                "processed_at": _utc_days_ago(8),
                "action": "opened",
                "state_key": "acme/demo#1",
            },
            "new-delivery": {
                "processed_at": _utc_now(),
                "action": "opened",
                "state_key": "acme/demo#2",
            },
        },
    )

    store = JsonFileStateStore(config.state_file)
    stats = prune_bot1_state(config, store, check_orphan_pending=False)

    assert stats.removed_cleaned_syncs == 1
    assert stats.removed_deliveries == 1
    assert stats.removed_orphan_pending == 0

    data = json.loads(config.state_file.read_text(encoding="utf-8"))
    assert "acme/demo#1" not in data["syncs"]
    assert "acme/demo#2" in data["syncs"]
    assert "acme/demo#3" in data["syncs"]
    assert "old-delivery" not in data["deliveries"]
    assert "new-delivery" in data["deliveries"]


def test_prune_dry_run_does_not_write(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _seed_state(
        config.state_file,
        deliveries={
            "old-delivery": {
                "processed_at": _utc_days_ago(8),
                "action": "opened",
                "state_key": "acme/demo#1",
            },
        },
    )
    store = JsonFileStateStore(config.state_file)
    stats = prune_bot1_state(config, store, dry_run=True, check_orphan_pending=False)

    assert stats.removed_deliveries == 1
    data = json.loads(config.state_file.read_text(encoding="utf-8"))
    assert "old-delivery" in data["deliveries"]


def test_prune_removes_orphan_pending_unmapped(tmp_path: Path) -> None:
    target = MirrorTarget(gitcode_owner="gc-org", gitcode_repo="demo-mirror")
    config = replace(
        _config(tmp_path),
        mirror_map=MirrorMap(entries={"acme/demo": target}, default=None),
    )
    pending = PendingPR(
        state_key="unknown/repo#9",
        github_repo="unknown/repo",
        github_pr=9,
        head_repo="unknown/repo",
        head_ref="feature",
        head_sha="abc",
        base_repo="unknown/repo",
        base_ref="main",
        base_sha="def",
        pr_title="Orphan",
        pr_url="https://github.com/unknown/repo/pull/9",
        last_action="opened",
        queued_at=_utc_now(),
        updated_at=_utc_now(),
    )
    _seed_state(
        config.state_file,
        pending_prs={pending.state_key: pending.to_dict()},
    )

    store = JsonFileStateStore(config.state_file)
    stats = prune_bot1_state(config, store)

    assert stats.removed_orphan_pending == 1
    assert stats.orphan_pending_reasons == {"unmapped_github_repo": 1}
    assert store.list_pending_prs() == []


@patch("bot1_pr_mirror.state_prune.GitHubPRGate")
def test_prune_removes_orphan_pending_closed_pr(mock_gate_cls, tmp_path: Path) -> None:
    config = _config(tmp_path)
    pending = PendingPR(
        state_key="acme/demo#9",
        github_repo="acme/demo",
        github_pr=9,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def",
        pr_title="Closed",
        pr_url="https://github.com/acme/demo/pull/9",
        last_action="opened",
        queued_at=_utc_now(),
        updated_at=_utc_now(),
    )
    _seed_state(
        config.state_file,
        pending_prs={pending.state_key: pending.to_dict()},
    )

    gate = mock_gate_cls.return_value.__enter__.return_value
    gate.get_pr.return_value = {"state": "closed"}
    gate.is_pr_open.return_value = False

    store = JsonFileStateStore(config.state_file)
    stats = prune_bot1_state(config, store)

    assert stats.removed_orphan_pending == 1
    assert stats.orphan_pending_reasons == {"pr_not_open": 1}


@patch("bot1_pr_mirror.state_prune.GitHubPRGate")
def test_prune_removes_orphan_pending_not_found(mock_gate_cls, tmp_path: Path) -> None:
    config = _config(tmp_path)
    pending = PendingPR(
        state_key="acme/demo#10",
        github_repo="acme/demo",
        github_pr=10,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def",
        pr_title="Missing",
        pr_url="https://github.com/acme/demo/pull/10",
        last_action="opened",
        queued_at=_utc_now(),
        updated_at=_utc_now(),
    )
    _seed_state(
        config.state_file,
        pending_prs={pending.state_key: pending.to_dict()},
    )

    gate = mock_gate_cls.return_value.__enter__.return_value
    gate.get_pr.side_effect = httpx.HTTPStatusError(
        "not found",
        request=httpx.Request("GET", "https://api.github.com/test"),
        response=httpx.Response(404),
    )

    store = JsonFileStateStore(config.state_file)
    stats = prune_bot1_state(config, store)

    assert stats.removed_orphan_pending == 1
    assert stats.orphan_pending_reasons == {"pr_not_found": 1}


def test_is_orphan_pending_keeps_open_mapped_pr(tmp_path: Path) -> None:
    config = _config(tmp_path)
    pending = PendingPR(
        state_key="acme/demo#11",
        github_repo="acme/demo",
        github_pr=11,
        head_repo="acme/demo",
        head_ref="feature",
        head_sha="abc",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def",
        pr_title="Open",
        pr_url="https://github.com/acme/demo/pull/11",
        last_action="opened",
        queued_at=_utc_now(),
        updated_at=_utc_now(),
    )

    with patch("bot1_pr_mirror.state_prune.GitHubPRGate") as mock_gate_cls:
        gate = mock_gate_cls.return_value.__enter__.return_value
        gate.get_pr.return_value = {"state": "open"}
        gate.is_pr_open.return_value = True
        is_orphan, reason = is_orphan_pending(pending, config)

    assert is_orphan is False
    assert reason == ""
