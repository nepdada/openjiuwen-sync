"""Tests for webhook PR targeting (process only the payload PR)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.metadata import MirrorMetadata
from bot2_ci_writeback.models.ci_state import MirrorPRSnapshot
from bot2_ci_writeback.processor import CIResultProcessor
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.webhook import (
    ScheduledWork,
    parse_gitcode_mr_target,
    parse_gitcode_note_mutation,
    parse_github_pr_target,
)
from shared.config.mirror_map import MirrorMap, MirrorTarget


def test_parse_github_pr_target_from_review_comment() -> None:
    payload = {
        "action": "created",
        "repository": {"full_name": "openJiuwen-ai/test-sync"},
        "pull_request": {"number": 42},
    }
    assert parse_github_pr_target(payload) == ("openJiuwen-ai/test-sync", 42)


def test_parse_github_pr_target_from_issue_comment_on_pr() -> None:
    payload = {
        "action": "created",
        "repository": {"full_name": "acme/demo"},
        "issue": {"number": 7, "pull_request": {"url": "https://api.github.com/..."}},
    }
    assert parse_github_pr_target(payload) == ("acme/demo", 7)


def test_parse_github_pr_target_ignores_plain_issue() -> None:
    payload = {
        "action": "created",
        "repository": {"full_name": "acme/demo"},
        "issue": {"number": 7},
    }
    assert parse_github_pr_target(payload) is None


def test_parse_gitcode_mr_target_note_hook() -> None:
    payload = {
        "object_kind": "note",
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
        "merge_request": {"iid": 55},
    }
    assert parse_gitcode_mr_target(payload) == ("openJiuwen", "test-sync", 55)


def test_parse_gitcode_mr_target_missing_mr() -> None:
    payload = {
        "object_kind": "note",
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
    }
    assert parse_gitcode_mr_target(payload) is None


def test_parse_gitcode_note_mutation_explicit_update_action() -> None:
    payload = {
        "object_kind": "note",
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
        "merge_request": {"iid": 55},
        "object_attributes": {
            "id": 180234823,
            "note": "edited body",
            "action": "update",
            "created_at": "2026-07-15 10:00:00 UTC",
            "updated_at": "2026-07-15 11:00:00 UTC",
        },
    }
    mut = parse_gitcode_note_mutation(payload)
    assert mut is not None
    assert mut["action"] == "edited"
    assert mut["gitcode_note_id"] == "180234823"
    assert mut["body"] == "edited body"


def test_parse_gitcode_note_mutation_does_not_treat_object_kind_as_create() -> None:
    """Bug: falling back to object_kind=note was classified as created → gitcode_pr scan."""
    payload = {
        "object_kind": "note",
        "event_type": "note",
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
        "merge_request": {"iid": 55},
        "object_attributes": {
            "id": 180234823,
            "note": "edited without action field",
            "created_at": "2026-07-15 10:00:00 UTC",
            "updated_at": "2026-07-15 12:30:00 UTC",
        },
    }
    mut = parse_gitcode_note_mutation(payload)
    assert mut is not None
    assert mut["action"] == "edited"


def test_parse_gitcode_note_mutation_create_when_timestamps_equal() -> None:
    payload = {
        "object_kind": "note",
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
        "merge_request": {"iid": 55},
        "object_attributes": {
            "id": 99,
            "note": "brand new",
            "created_at": "2026-07-15 10:00:00 UTC",
            "updated_at": "2026-07-15 10:00:00 UTC",
        },
    }
    mut = parse_gitcode_note_mutation(payload)
    assert mut is not None
    assert mut["action"] == "created"


def _config(tmp_path: Path, *, entries: dict[str, MirrorTarget]) -> Bot2Config:
    return Bot2Config(
        github_token="gh",
        gitcode_token="gc",
        gitcode_branch_token="gc",
        mirror_map=MirrorMap(entries=entries, default=None),
        state_file=tmp_path / "state.json",
        poll_interval_seconds=60,
        writeback_retry_attempts=1,
        pending_max_attempts=10,
        enable_check_run=False,
        enable_cleanup=False,
        bot1_state_file=None,
        bot3_state_file=None,
        bot4_state_file=None,
        listen_host="127.0.0.1",
        listen_port=8081,
        webhook_secret="",
        enable_github_comment_sync=True,
    )


def test_run_for_github_pr_processes_only_matching_snapshot(tmp_path: Path) -> None:
    target = MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="test-sync")
    cfg = _config(tmp_path, entries={"openJiuwen-ai/test-sync": target})
    store = StateStore(cfg.state_file)
    snap = MirrorPRSnapshot(
        gitcode_pr_number=55,
        source_branch="github-pr-1-abc",
        title="[mirror]",
        body="",
        metadata=MirrorMetadata(
            github_pr=1,
            github_repo="openJiuwen-ai/test-sync",
            head_sha="a" * 40,
            base_branch="main",
        ),
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        labels=["ci-pipeline-passed"],
        ci_results=[],
        github_pr_open=True,
    )
    with CIResultProcessor(cfg, store, github_client=MagicMock()) as processor:
        with patch.object(processor, "_lookup_gitcode_pr_for_github", return_value=55):
            with patch.object(
                processor, "_process_one_gitcode_pr", return_value=["ok"]
            ) as one:
                with patch.object(processor, "run_once") as full:
                    outcomes = processor.run_for_github_pr("openJiuwen-ai/test-sync", 1)
        assert outcomes == ["ok"]
        one.assert_called_once_with(target, 55)
        full.assert_not_called()


def test_run_for_gitcode_pr_preserves_external_branch_repo(tmp_path: Path) -> None:
    target = MirrorTarget(
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
    )
    cfg = _config(tmp_path, entries={"openJiuwen-ai/test-sync": target})
    store = StateStore(cfg.state_file)
    with CIResultProcessor(cfg, store, github_client=MagicMock()) as processor:
        with patch.object(processor, "_process_one_gitcode_pr", return_value=[]) as one:
            processor.run_for_gitcode_pr("openJiuwen", "test-sync", 58)
        one.assert_called_once()
        used = one.call_args.args[0]
        assert used.branch_full_name == "openjiuwen-sync/bot1-branches-test-sync"
        assert used.uses_external_branch_repo is True


def test_run_for_github_pr_skips_unmapped(tmp_path: Path) -> None:
    cfg = _config(tmp_path, entries={})
    store = StateStore(cfg.state_file)
    with CIResultProcessor(cfg, store, github_client=MagicMock()) as processor:
        with patch.object(processor, "run_once") as full:
            outcomes = processor.run_for_github_pr("other/repo", 9)
        assert outcomes == []
        full.assert_not_called()


def test_scheduled_work_identity() -> None:
    a = ScheduledWork.github_pr(source="github", github_repo="a/b", github_pr=1)
    b = ScheduledWork.github_pr(source="github", github_repo="a/b", github_pr=1)
    c = ScheduledWork.full(source="reconcile")
    assert a == b
    assert a != c
    assert hash(a) == hash(b)
