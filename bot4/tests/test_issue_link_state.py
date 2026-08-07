"""PrMapping issue-link field round-trip through StateStore."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.state import PrMapping, StateStore


def test_pr_mapping_roundtrips_backport_pr(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=70,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=81,
            github_branch="sync/pr-70",
            backport_pr=True,
        )
    )
    store2 = StateStore(tmp_path / "bot4-pr-state.json")
    m = store2.get_mapping("openJiuwen/test-sync", 70)
    assert m is not None
    assert m.backport_pr is True


def test_old_mapping_without_backport_pr_defaults_false(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/test-sync#1": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 1,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 2,
                        "github_branch": "sync/pr-1",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(path)
    m = store.get_mapping("openJiuwen/test-sync", 1)
    assert m is not None
    assert m.backport_pr is False


def test_pr_mapping_roundtrips_issue_link_fields(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=69,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=80,
            github_branch="sync/pr-69",
            github_fork_repo="openjiuwenai/test-sync",
            head_sha="abc",
            known_pairs=[(10, 20)],
            tombstones=[
                {
                    "github_issue": 11,
                    "gitcode_issue": 21,
                    "removed_by": "gitcode",
                    "removed_at": "2026-07-24T00:00:00+00:00",
                    "reason": "unlinked",
                }
            ],
            pending_issue_links=[
                {
                    "side": "gitcode",
                    "issue": 99,
                    "reason": "unmapped",
                    "first_seen_at": "2026-07-24T00:00:00+00:00",
                    "last_attempt_at": "2026-07-24T00:00:00+00:00",
                    "attempts": 1,
                }
            ],
            github_managed_block_hash="deadbeef",
            gitcode_managed_block_hash="cafebabe",
            last_github_native_issues=[10],
        )
    )
    store2 = StateStore(tmp_path / "bot4-pr-state.json")
    m = store2.get_mapping("openJiuwen/test-sync", 69)
    assert m is not None
    assert m.known_pairs == [(10, 20)]
    assert m.tombstones[0]["github_issue"] == 11
    assert m.pending_issue_links[0]["issue"] == 99
    assert m.github_managed_block_hash == "deadbeef"
    assert m.last_github_native_issues == [10]


def test_old_mapping_without_issue_link_fields_loads(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/test-sync#69": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 69,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 80,
                        "github_branch": "sync/pr-69",
                        "github_fork_repo": "openjiuwenai/test-sync",
                        "head_sha": "abc",
                        "updated_at": "2026-07-24T00:00:00+00:00",
                    }
                },
                "processed_deliveries": [],
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(path)
    m = store.get_mapping("openJiuwen/test-sync", 69)
    assert m is not None
    assert m.known_pairs == []
    assert m.tombstones == []
    assert m.pending_issue_links == []
    assert m.github_managed_block_hash == ""
    assert m.gitcode_managed_block_hash == ""
    assert m.last_github_native_issues == []


def test_remove_mapping_deletes_issue_link_substate(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=69,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=80,
            github_branch="sync/pr-69",
            known_pairs=[(10, 20)],
            tombstones=[{"github_issue": 11, "gitcode_issue": 21, "removed_by": "gitcode", "removed_at": "2026-07-24T00:00:00+00:00"}],
        )
    )
    assert store.remove_mapping("openJiuwen/test-sync", 69) is True
    assert store.get_mapping("openJiuwen/test-sync", 69) is None


def test_tombstone_mapping_keeps_github_pr_for_rewrite(tmp_path: Path) -> None:
    """After GitCode merge, keep the row so body rewrite can still resolve #MR."""
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=74,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=120,
            github_branch="sync/pr-74",
        )
    )
    assert store.tombstone_mapping("openJiuwen/test-sync", 74) is True
    kept = store.get_mapping("openJiuwen/test-sync", 74)
    assert kept is not None
    assert kept.status == "merged"
    assert kept.github_pr == 120
    assert store.iter_active_mappings() == []
    assert len(store.iter_mappings()) == 1


def test_old_mapping_defaults_to_active_status(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/test-sync#69": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 69,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 80,
                        "github_branch": "sync/pr-69",
                    }
                },
                "processed_deliveries": [],
            }
        ),
        encoding="utf-8",
    )
    m = StateStore(path).get_mapping("openJiuwen/test-sync", 69)
    assert m is not None
    assert m.status == "active"


def test_prune_merge_tombstones_by_age_keeps_active_and_pending(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    store = StateStore(tmp_path / "bot4-pr-state.json")
    now = datetime(2026, 7, 29, tzinfo=timezone.utc)
    old = (now - timedelta(days=100)).isoformat()
    recent = (now - timedelta(days=10)).isoformat()

    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=1,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=1,
            github_branch="sync/pr-1",
            status="active",
        )
    )
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=2,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=2,
            github_branch="sync/pr-2",
            status="merged",
            merged_at=old,
            updated_at=old,
        )
    )
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=3,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=3,
            github_branch="sync/pr-3",
            status="merged",
            merged_at=recent,
            updated_at=recent,
        )
    )
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=4,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=4,
            github_branch="sync/pr-4",
            status="merged",
            merged_at=old,
            updated_at=old,
            pending_issue_links=[
                {
                    "side": "github",
                    "issue": 9,
                    "reason": "bot3_mapping_not_found",
                    "first_seen_at": old,
                    "last_attempt_at": old,
                    "attempts": 1,
                }
            ],
        )
    )

    stats = store.prune_merge_tombstones(
        retention_days=90,
        max_entries=10000,
        now=now,
    )
    assert stats.removed_by_age == 1
    assert stats.protected_pending == 1
    assert store.get_mapping("openJiuwen/test-sync", 1) is not None
    assert store.get_mapping("openJiuwen/test-sync", 2) is None
    assert store.get_mapping("openJiuwen/test-sync", 3) is not None
    assert store.get_mapping("openJiuwen/test-sync", 4) is not None


def test_prune_merge_tombstones_by_cap_keeps_newest(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    store = StateStore(tmp_path / "bot4-pr-state.json")
    now = datetime(2026, 7, 29, tzinfo=timezone.utc)
    for i in range(5):
        stamp = (now - timedelta(days=i)).isoformat()
        store.upsert_mapping(
            PrMapping(
                gitcode_repo="openJiuwen/test-sync",
                gitcode_mr=i + 1,
                github_repo="openJiuwen-ai/test-sync",
                github_pr=i + 1,
                github_branch=f"sync/pr-{i + 1}",
                status="merged",
                merged_at=stamp,
                updated_at=stamp,
            )
        )

    stats = store.prune_merge_tombstones(
        retention_days=365,
        max_entries=2,
        now=now,
    )
    assert stats.removed_by_cap == 3
    assert stats.remaining_merged == 2
    # Newest merged_at kept (days 0 and 1).
    assert store.get_mapping("openJiuwen/test-sync", 1) is not None
    assert store.get_mapping("openJiuwen/test-sync", 2) is not None
    assert store.get_mapping("openJiuwen/test-sync", 5) is None


def test_tombstone_mapping_sets_merged_at(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=74,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=120,
            github_branch="sync/pr-74",
        )
    )
    assert store.tombstone_mapping("openJiuwen/test-sync", 74) is True
    kept = store.get_mapping("openJiuwen/test-sync", 74)
    assert kept is not None
    assert kept.status == "merged"
    assert kept.merged_at
