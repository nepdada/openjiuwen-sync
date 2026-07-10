"""Tests for idempotency state store."""

from __future__ import annotations

from pathlib import Path

from bot0_gitcode_sync.state.store import StateStore, SyncRecord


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
