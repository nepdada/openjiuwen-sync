"""Tests for idempotency state store."""

from __future__ import annotations

from pathlib import Path

from bot0_gitcode_sync.state.store import NativeExportRecord, StateStore, SyncRecord


def test_mark_processed_persists(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    key = StateStore.dedup_key(
        repo="openJiuwen/test-sync",
        mr_id=123,
        merge_sha="abc123def4567890abcdef1234567890abcdef12",
    )
    store.mark_processed(
        key,
        SyncRecord(
            repo="openJiuwen/test-sync",
            mr_id=123,
            merge_sha="abc123def4567890abcdef1234567890abcdef12",
            target_branch="develop",
            github_push_sha="abc123def4567890abcdef1234567890abcdef12",
            github_repo="openJiuwen-ai/test-sync",
            github_pr=42,
            processed_at="2026-06-16T10:00:00+00:00",
        ),
    )
    store.save()

    reloaded = StateStore(path)
    assert reloaded.is_processed(key)
    record = reloaded.get_record(key)
    assert record is not None
    assert record.github_pr == 42


def test_native_export_persists(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store = StateStore(path)
    key = StateStore.dedup_key(
        repo="openJiuwen/test-sync",
        mr_id=123,
        merge_sha="abc123def4567890abcdef1234567890abcdef12",
    )
    store.mark_native_export(
        key,
        NativeExportRecord(
            gitcode_repo="openJiuwen/test-sync",
            merge_request_id=123,
            merge_commit_sha="abc123def4567890abcdef1234567890abcdef12",
            github_repo="openJiuwen-ai/test-sync",
            github_pr_number=99,
            github_export_branch="gitcode-mr-123-abc123d",
            export_status="merged",
            merge_method="merge",
        ),
    )
    store.save()

    reloaded = StateStore(path)
    record = reloaded.get_native_export(key)
    assert record is not None
    assert record.github_pr_number == 99
    assert record.export_status == "merged"


def test_save_is_noop_and_does_not_clobber(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    store_a = StateStore(path)
    key_a = StateStore.dedup_key(repo="r", mr_id=1, merge_sha="a" * 40)
    key_b = StateStore.dedup_key(repo="r", mr_id=2, merge_sha="b" * 40)
    store_a.mark_processed(
        key_a,
        SyncRecord(repo="r", mr_id=1, merge_sha="a" * 40, target_branch="main"),
    )

    store_b = StateStore(path)
    store_b.mark_processed(
        key_b,
        SyncRecord(repo="r", mr_id=2, merge_sha="b" * 40, target_branch="main"),
    )

    # Stale in-memory store_a must not wipe key_b via save().
    store_a.save()
    reloaded = StateStore(path)
    assert reloaded.is_processed(key_a)
    assert reloaded.is_processed(key_b)


def test_get_state_store_returns_process_singleton(tmp_path: Path) -> None:
    from bot0_gitcode_sync.state.store import get_state_store, reset_shared_state_stores

    reset_shared_state_stores()
    path = tmp_path / "shared-state.json"
    a = get_state_store(path)
    b = get_state_store(path)
    assert a is b
    key = StateStore.dedup_key(repo="r", mr_id=1, merge_sha="f" * 40)
    a.mark_processed(
        key,
        SyncRecord(repo="r", mr_id=1, merge_sha="f" * 40, target_branch="main"),
    )
    assert b.is_processed(key)
    reset_shared_state_stores()
    c = get_state_store(path)
    assert c is not a
    assert c.is_processed(key)
