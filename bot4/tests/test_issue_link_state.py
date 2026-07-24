"""PrMapping issue-link field round-trip through StateStore."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.state import PrMapping, StateStore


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
