"""Comment retention prune for closed issue mappings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot3_issue_sync.state import CommentMapping, IssueMapping, StateStore


def _issue(store: StateStore, *, closed_at: str = "") -> None:
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            closed_at=closed_at,
        )
    )


def _comment(store: StateStore, comment_id: str, github_comment_id: int) -> None:
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            gitcode_comment_id=comment_id,
            github_repo="gh/r",
            github_issue_number=10,
            github_comment_id=github_comment_id,
        )
    )


def test_prune_compacts_old_closed_issue_fields(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    now = datetime(2026, 8, 4, tzinfo=timezone.utc)
    old = (now - timedelta(days=100)).isoformat()
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            gitcode_issue_id="gid-1",
            github_issue_node_id="node-1",
            body_hash="deadbeef",
            field_hash="cafebabe",
            field_write_at="2026-01-01T00:00:00+00:00",
            last_write_source="github",
            last_write_at="2026-01-01T00:00:00+00:00",
            last_synced_gitcode_updated_at="2026-01-01T00:00:00+00:00",
            security_sync_halted=True,
            closed_at=old,
        )
    )
    store.save()
    stats = store.prune_stale_comments(retention_days=90, now=now)
    assert stats.compacted_issues == 1
    mapping = store.get_issue("gc/r", 1)
    assert mapping is not None
    assert mapping.github_issue_number == 10
    assert mapping.gitcode_issue_id == "gid-1"
    assert mapping.github_issue_node_id == "node-1"
    assert mapping.security_sync_halted is True
    assert mapping.closed_at == old
    assert mapping.body_hash == ""
    assert mapping.field_hash == ""
    assert mapping.field_write_at == ""
    assert mapping.last_write_source == ""
    assert mapping.last_write_at == ""
    assert mapping.last_synced_gitcode_updated_at == ""
    # Idempotent.
    again = store.prune_stale_comments(retention_days=90, now=now)
    assert again.compacted_issues == 0


def test_prune_does_not_compact_recently_closed_issue(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    now = datetime(2026, 8, 4, tzinfo=timezone.utc)
    recent = (now - timedelta(days=10)).isoformat()
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            body_hash="keep-me",
            closed_at=recent,
        )
    )
    store.save()
    stats = store.prune_stale_comments(retention_days=90, now=now)
    assert stats.compacted_issues == 0
    assert store.get_issue("gc/r", 1).body_hash == "keep-me"


def test_loads_legacy_issue_without_closed_at(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        '{"issues":{"gc/r#1":{"gitcode_repo":"gc/r","gitcode_issue_number":1,'
        '"github_repo":"gh/r","github_issue_number":10}}}',
        encoding="utf-8",
    )
    store = StateStore(path)
    mapping = store.get_issue("gc/r", 1)
    assert mapping is not None
    assert mapping.closed_at == ""


def test_set_issue_closed_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    _issue(store)
    store.set_issue_closed("gc/r", 1, closed=True, closed_at="2026-01-01T00:00:00+00:00")
    store.save()
    assert store.get_issue("gc/r", 1).closed_at.startswith("2026-01-01")
    store.set_issue_closed("gc/r", 1, closed=False)
    assert store.get_issue("gc/r", 1).closed_at == ""


def test_prune_stale_comments_removes_only_old_closed(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    now = datetime(2026, 8, 4, tzinfo=timezone.utc)
    old = (now - timedelta(days=100)).isoformat()
    recent = (now - timedelta(days=10)).isoformat()

    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            github_repo="gh/r",
            github_issue_number=10,
            closed_at=old,
        )
    )
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=2,
            github_repo="gh/r",
            github_issue_number=11,
            closed_at=recent,
        )
    )
    store.put_issue(
        IssueMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=3,
            github_repo="gh/r",
            github_issue_number=12,
            closed_at="",
        )
    )
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=1,
            gitcode_comment_id="c1",
            github_repo="gh/r",
            github_issue_number=10,
            github_comment_id=101,
        )
    )
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=2,
            gitcode_comment_id="c2",
            github_repo="gh/r",
            github_issue_number=11,
            github_comment_id=102,
        )
    )
    store.put_comment(
        CommentMapping(
            gitcode_repo="gc/r",
            gitcode_issue_number=3,
            gitcode_comment_id="c3",
            github_repo="gh/r",
            github_issue_number=12,
            github_comment_id=103,
        )
    )
    store.save()

    stats = store.prune_stale_comments(retention_days=90, now=now)
    assert stats.pruned_comments == 1
    assert stats.scanned_closed_issues == 2
    assert store.get_comment("gc/r", 1, "c1") is None
    assert store.get_comment("gc/r", 2, "c2") is not None
    assert store.get_comment("gc/r", 3, "c3") is not None
    # Issue mappings retained.
    assert store.get_issue("gc/r", 1) is not None


def test_prune_retention_zero_is_noop(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    _issue(store, closed_at="2020-01-01T00:00:00+00:00")
    _comment(store, "c1", 101)
    store.save()
    stats = store.prune_stale_comments(retention_days=0)
    assert stats.pruned_comments == 0
    assert store.get_comment("gc/r", 1, "c1") is not None


def test_prune_tombstone_survives_peer_merge(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    peer = StateStore(path)
    _issue(peer, closed_at="2020-01-01T00:00:00+00:00")
    _comment(peer, "c1", 101)
    peer.save()

    local = StateStore(path, reload_on_save=True)
    assert local.get_comment("gc/r", 1, "c1") is not None
    stats = local.prune_stale_comments(
        retention_days=30,
        now=datetime(2026, 8, 4, tzinfo=timezone.utc),
    )
    assert stats.pruned_comments == 1
    # Peer still has the old comment on disk until local save; after save+merge
    # tombstone must keep the prune.
    local.save()
    reloaded = StateStore(path)
    assert reloaded.get_comment("gc/r", 1, "c1") is None


def test_maybe_prune_throttles(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot3-issue-state.json")
    _issue(store, closed_at="2020-01-01T00:00:00+00:00")
    _comment(store, "c1", 101)
    now = datetime(2026, 8, 4, tzinfo=timezone.utc)
    first = store.maybe_prune_stale_comments(
        retention_days=30, min_interval_seconds=3600, now=now
    )
    assert first.pruned_comments == 1
    _comment(store, "c2", 102)
    second = store.maybe_prune_stale_comments(
        retention_days=30, min_interval_seconds=3600, now=now
    )
    assert second.pruned_comments == 0
    assert store.get_comment("gc/r", 1, "c2") is not None
    forced = store.maybe_prune_stale_comments(
        retention_days=30, min_interval_seconds=3600, now=now, force=True
    )
    assert forced.pruned_comments == 1
    assert store.get_comment("gc/r", 1, "c2") is None
