"""Tests for bot2 state prune / cleaned_up compact."""

from __future__ import annotations

from pathlib import Path

from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.state.store import StateStore


def test_mark_cleaned_up_compacts_comment_maps(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 7)
    store.mark_comment_synced(key, "111")
    store.mark_github_comment_id(key, "111", 9001)
    store.mark_gitcode_comment_from_github(key, "9002", "gc-2")
    store.mark_cleaned_up(key, cleaned_up_at="2026-01-01T00:00:00Z")

    assert store.is_cleaned_up(key) is True
    assert store.get_synced_comment_ids(key) == set()
    assert store.get_github_comment_id(key, "111") is None
    assert store.get_synced_github_comment_ids(key) == set()


def test_mark_inactive_skip_preserves_comment_maps(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 8)
    store.mark_comment_synced(key, "55")
    store.mark_inactive_skip(key, reason="merged", skipped_at="2026-02-01T00:00:00Z")

    assert store.is_inactive_skip(key) is True
    assert store.inactive_skip_reason(key) == "merged"
    assert store.get_synced_comment_ids(key) == {"55"}


def test_prune_keeps_cleaned_tombstones_forever(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    old_cleaned = StateStore.gitcode_pr_key("org", "mirror", 1)
    inactive = StateStore.gitcode_pr_key("org", "mirror", 3)
    active = StateStore.gitcode_pr_key("org", "mirror", 4)

    store.mark_cleaned_up(old_cleaned, cleaned_up_at="2020-01-01T00:00:00Z")
    store.mark_comment_synced(inactive, "77")
    store.mark_inactive_skip(inactive, reason="merged", skipped_at="2020-01-01T00:00:00Z")
    store.mark_comment_synced(active, "99")

    old_payload = WritebackPayload(
        github_repo="acme/demo",
        github_pr=1,
        head_sha="oldsha",
        status=CIStatus.SUCCESSFUL,
        comment_body="x",
        gitcode_comment_id="1",
    )
    store.mark_written(old_payload, written_at="2020-01-01T00:00:00Z")

    stats = store.prune_stale_state(retention_days=30)
    assert stats.compacted_syncs == 0  # already compacted on mark_cleaned_up
    assert store.is_cleaned_up(old_cleaned) is True
    assert store.is_inactive_skip(inactive) is True
    assert store.get_synced_comment_ids(inactive) == {"77"}
    assert store.get_synced_comment_ids(active) == {"99"}
    assert store.is_duplicate(old_payload) is True


def test_prune_compacts_review_only_cleaned_maps(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 9)
    store.mark_cleaned_up(key, cleaned_up_at="2026-07-20T00:00:00Z")
    # Simulate a legacy fat cleaned row that only retained review maps.
    with store._lock:  # noqa: SLF001
        state = store._state.gitcode_sync[key]  # noqa: SLF001
        state.github_review_comment_ids = ["gc-r1"]
        state.synced_github_review_ids = ["9001"]
        state.gitcode_discussion_resolved = {"d1": True}
        state.github_review_thread_ids = {"9001": "PRRT_1"}

    stats = store.prune_stale_state(retention_days=30)
    assert stats.compacted_syncs == 1
    assert store.is_cleaned_up(key) is True
    with store._lock:  # noqa: SLF001
        state = store._state.gitcode_sync[key]  # noqa: SLF001
        assert state.github_review_comment_ids == []
        assert state.synced_github_review_ids == []
        assert state.gitcode_discussion_resolved == {}
        assert state.github_review_thread_ids == {}


def test_prune_retention_zero_is_noop(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 1)
    store.mark_cleaned_up(key, cleaned_up_at="2020-01-01T00:00:00Z")
    with store._lock:  # noqa: SLF001
        store._state.gitcode_sync[key].synced_comment_ids = ["legacy"]  # noqa: SLF001
    stats = store.prune_stale_state(retention_days=0)
    assert stats.any_changed is False
    assert store.get_synced_comment_ids(key) == {"legacy"}
