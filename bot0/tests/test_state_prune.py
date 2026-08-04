"""Tests for bot0 state prune and cross-process flock."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from multiprocessing import Process, Queue
from pathlib import Path
from unittest.mock import MagicMock

from bot0_gitcode_sync.state.store import (
    COMMENT_SYNC_STATUS_PENDING,
    NativeExportRecord,
    StatePruneStats,
    StateStore,
    SyncRecord,
)
from bot0_gitcode_sync.state_prune import prune_bot0_state


def _old_iso(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def test_prune_removes_old_terminal_exports_and_jobs_but_keeps_processed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    old_key = "repo:1:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    new_key = "repo:2:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    store.mark_processed(
        old_key,
        SyncRecord(
            repo="repo",
            mr_id=1,
            merge_sha="a" * 40,
            target_branch="main",
            processed_at=_old_iso(40),
        ),
    )
    store.mark_processed(
        new_key,
        SyncRecord(
            repo="repo",
            mr_id=2,
            merge_sha="b" * 40,
            target_branch="main",
            processed_at=_old_iso(1),
        ),
    )
    store.mark_native_export(
        old_key,
        NativeExportRecord(
            gitcode_repo="repo",
            merge_request_id=1,
            merge_commit_sha="a" * 40,
            github_repo="gh/repo",
            processed_at=_old_iso(40),
        ),
    )
    store.upsert_comment_sync_job(
        job_key=old_key,
        gitcode_repo="repo",
        gitcode_mr=1,
        merge_sha="a" * 40,
        github_repo="gh/repo",
        github_pr=1,
    )
    store.mark_comment_sync_job_done(old_key)
    # Force updated_at old after done.
    with store._exclusive():
        store._reload_unlocked()
        job = store._state.comment_sync_jobs[old_key]
        job.updated_at = _old_iso(40)
        store._write_unlocked()

    stats = store.prune_stale_state(retention_days=30)
    assert stats.removed_native_exports == 1
    assert stats.removed_comment_sync_jobs == 1
    # Idempotency keys must survive age prune (poll / replay safety).
    assert store.is_processed(old_key)
    assert store.is_processed(new_key)
    assert store.get_native_export(old_key) is None
    assert store.get_comment_sync_job(old_key) is None


def test_prune_keeps_native_export_while_comment_job_active(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    key = "repo:3:cccccccccccccccccccccccccccccccccccccccc"
    store.mark_native_export(
        key,
        NativeExportRecord(
            gitcode_repo="repo",
            merge_request_id=3,
            merge_commit_sha="c" * 40,
            github_repo="gh/repo",
            processed_at=_old_iso(40),
        ),
    )
    store.upsert_comment_sync_job(
        job_key=key,
        gitcode_repo="repo",
        gitcode_mr=3,
        merge_sha="c" * 40,
        github_repo="gh/repo",
        github_pr=3,
    )
    job = store.get_comment_sync_job(key)
    assert job is not None
    assert job.status == COMMENT_SYNC_STATUS_PENDING

    stats = store.prune_stale_state(retention_days=30)
    assert stats.removed_native_exports == 0
    assert store.get_native_export(key) is not None


def test_prune_keeps_native_export_until_processed(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    key = "repo:5:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    store.mark_native_export(
        key,
        NativeExportRecord(
            gitcode_repo="repo",
            merge_request_id=5,
            merge_commit_sha="e" * 40,
            github_repo="gh/repo",
            github_pr_number=55,
            export_status="merged",
            processed_at=_old_iso(40),
        ),
    )

    stats = store.prune_stale_state(retention_days=30)
    assert stats.removed_native_exports == 0
    assert store.get_native_export(key) is not None

    store.mark_processed(
        key,
        SyncRecord(
            repo="repo",
            mr_id=5,
            merge_sha="e" * 40,
            target_branch="main",
            processed_at=_old_iso(40),
        ),
    )
    stats = store.prune_stale_state(retention_days=30)
    assert stats.removed_native_exports == 1
    assert store.get_native_export(key) is None


def test_prune_retention_zero_is_noop(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    key = "repo:4:dddddddddddddddddddddddddddddddddddddddd"
    store.mark_native_export(
        key,
        NativeExportRecord(
            gitcode_repo="repo",
            merge_request_id=4,
            merge_commit_sha="d" * 40,
            github_repo="gh/repo",
            processed_at=_old_iso(100),
        ),
    )
    stats = store.prune_stale_state(retention_days=0)
    assert not stats.any_removed
    assert store.get_native_export(key) is not None


def test_prune_bot0_state_skips_when_retention_non_positive(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot0-state.json")
    store.prune_stale_state = MagicMock()  # type: ignore[method-assign]
    stats = prune_bot0_state(store, retention_days=0)
    assert not stats.any_removed
    store.prune_stale_state.assert_not_called()


def test_prune_bot0_state_swallows_store_errors(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot0-state.json")
    store.prune_stale_state = MagicMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    stats = prune_bot0_state(store, retention_days=30)
    assert isinstance(stats, StatePruneStats)
    assert not stats.any_removed


def test_prune_bot0_state_logs_when_items_removed(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot0-state.json")
    store.prune_stale_state = MagicMock(  # type: ignore[method-assign]
        return_value=StatePruneStats(removed_native_exports=2, removed_comment_sync_jobs=1),
    )
    stats = prune_bot0_state(store, retention_days=14)
    assert stats.removed_native_exports == 2
    assert stats.removed_comment_sync_jobs == 1
    assert stats.any_removed


def _mark_worker(path: str, key: str, ready: Queue, go: Queue) -> None:
    store = StateStore(Path(path))
    ready.put("ready")
    go.get()
    time.sleep(0.02)
    store.mark_processed(
        key,
        SyncRecord(
            repo="repo",
            mr_id=int(key.split(":")[1]),
            merge_sha=key.split(":")[2],
            target_branch="main",
            processed_at=datetime.now(timezone.utc).isoformat(),
        ),
    )


def test_concurrent_mark_processed_from_two_processes_preserve_both(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    StateStore(path).save()

    ready: Queue = Queue()
    go: Queue = Queue()
    key1 = "repo:1:" + ("a" * 40)
    key2 = "repo:2:" + ("b" * 40)
    workers = [
        Process(target=_mark_worker, args=(str(path), key1, ready, go)),
        Process(target=_mark_worker, args=(str(path), key2, ready, go)),
    ]
    for worker in workers:
        worker.start()
    ready.get()
    ready.get()
    go.put("go")
    go.put("go")
    for worker in workers:
        worker.join(timeout=10)
        assert worker.exitcode == 0

    store = StateStore(path)
    assert store.is_processed(key1)
    assert store.is_processed(key2)
    assert path.with_suffix(path.suffix + ".lock").is_file()
