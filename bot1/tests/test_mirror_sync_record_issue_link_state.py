"""MirrorSyncRecord issue-link state fields and legacy migration."""

from __future__ import annotations

from pathlib import Path

from bot1_pr_mirror.models.state import (
    IssueLinkPair,
    IssueLinkTombstone,
    MirrorSnapshot,
    MirrorSyncRecord,
    PendingIssueLink,
)


def test_mirror_sync_record_roundtrips_new_issue_link_fields(tmp_path: Path) -> None:
    record = MirrorSyncRecord(
        state_key="acme/demo#1",
        github_pr=1,
        github_repo="acme/demo",
        mirror_branch="github-pr-1",
        base_branch="main",
        gitcode_owner="gc",
        gitcode_repo="demo",
        known_pairs=[
            IssueLinkPair(github_issue=10, gitcode_issue=20),
            IssueLinkPair(github_issue=11, gitcode_issue=21),
        ],
        tombstones=[
            IssueLinkTombstone(
                github_issue=10,
                gitcode_issue=20,
                removed_by="github",
                removed_at="2026-07-23T11:00:00+00:00",
                reason="user_unlinked",
            ),
        ],
        github_managed_block_hash="abc123",
        gitcode_managed_block_hash="def456",
        last_github_native_issues=[10, 11],
        pair_line_ok=True,
        pending_issue_links=[
            PendingIssueLink(
                side="github",
                issue=99,
                reason="bot3_mapping_not_found",
                first_seen_at="2026-07-23T10:00:00+00:00",
                last_attempt_at="2026-07-23T11:00:00+00:00",
                attempts=2,
            ),
        ],
    )

    restored = MirrorSyncRecord.from_dict(record.to_dict())
    assert restored == record


def test_from_dict_migrates_legacy_linked_issue_pairs() -> None:
    raw = {
        "state_key": "acme/demo#1",
        "github_pr": 1,
        "github_repo": "acme/demo",
        "mirror_branch": "github-pr-1",
        "base_branch": "main",
        "gitcode_owner": "gc",
        "gitcode_repo": "demo",
        "linked_issue_pairs": [[10, 20], [11, 21]],
        "pending_github_issue_links": [99],
        "pending_gitcode_issue_links": [88],
    }
    rec = MirrorSyncRecord.from_dict(raw)
    assert {(p.github_issue, p.gitcode_issue) for p in rec.known_pairs} == {(10, 20), (11, 21)}
    sides = {(p.side, p.issue) for p in rec.pending_issue_links}
    assert ("github", 99) in sides
    assert ("gitcode", 88) in sides


def _minimal_raw(**overrides: object) -> dict:
    raw = {
        "state_key": "acme/demo#1",
        "github_pr": 1,
        "github_repo": "acme/demo",
        "mirror_branch": "github-pr-1",
        "base_branch": "main",
        "gitcode_owner": "gc",
        "gitcode_repo": "demo",
    }
    raw.update(overrides)
    return raw


def test_from_dict_migrates_unpaired_linked_gitcode_issues_to_pending() -> None:
    rec = MirrorSyncRecord.from_dict(
        _minimal_raw(linked_gitcode_issues=[20, 21])
    )
    assert rec.known_pairs == []
    assert rec.linked_issue_pairs == []
    pending = {(p.side, p.issue, p.reason) for p in rec.pending_issue_links}
    assert pending == {
        ("gitcode", 20, "legacy_unpaired"),
        ("gitcode", 21, "legacy_unpaired"),
    }


def test_from_dict_migrates_unpaired_linked_github_issues_to_pending() -> None:
    rec = MirrorSyncRecord.from_dict(
        _minimal_raw(linked_github_issues=[715, 716])
    )
    assert rec.known_pairs == []
    pending = {(p.side, p.issue, p.reason) for p in rec.pending_issue_links}
    assert pending == {
        ("github", 715, "legacy_unpaired"),
        ("github", 716, "legacy_unpaired"),
    }


def test_from_dict_migrates_pairs_and_unpaired_linked_lists() -> None:
    rec = MirrorSyncRecord.from_dict(
        _minimal_raw(
            linked_issue_pairs=[[10, 20]],
            linked_gitcode_issues=[20, 21],
            linked_github_issues=[715],
        )
    )
    assert {(p.github_issue, p.gitcode_issue) for p in rec.known_pairs} == {(10, 20)}
    pending = {(p.side, p.issue, p.reason) for p in rec.pending_issue_links}
    assert ("gitcode", 21, "legacy_unpaired") in pending
    assert ("github", 715, "legacy_unpaired") in pending
    assert ("gitcode", 20, "legacy_unpaired") not in pending
    assert ("github", 10, "legacy_unpaired") not in pending


def test_from_dict_migrates_invalid_linked_issue_pairs_to_pending() -> None:
    rec = MirrorSyncRecord.from_dict(
        _minimal_raw(linked_issue_pairs=[[0, 21], [10, 20]])
    )
    assert {(p.github_issue, p.gitcode_issue) for p in rec.known_pairs} == {(10, 20)}
    pending = {(p.side, p.issue, p.reason) for p in rec.pending_issue_links}
    assert pending == {("gitcode", 21, "legacy_unpaired")}


def test_from_dict_skips_legacy_migration_when_new_fields_present_empty() -> None:
    rec = MirrorSyncRecord.from_dict(
        _minimal_raw(
            known_pairs=[],
            pending_issue_links=[],
            linked_issue_pairs=[[10, 20]],
            linked_gitcode_issues=[21],
            linked_github_issues=[715],
            pending_github_issue_links=[99],
            pending_gitcode_issue_links=[88],
        )
    )
    assert rec.known_pairs == []
    assert rec.pending_issue_links == []


def test_capped_snapshots_keeps_newest() -> None:
    record = MirrorSyncRecord(
        state_key="acme/demo#1",
        github_pr=1,
        github_repo="acme/demo",
        mirror_branch="github-pr-1",
        base_branch="main",
        gitcode_owner="gc",
        gitcode_repo="demo",
        snapshots=[
            MirrorSnapshot(mirror_branch="github-pr-1", head_sha=f"{i:040x}")
            for i in range(5)
        ],
    )
    capped = record.capped_snapshots(2)
    assert len(capped) == 2
    assert capped[0].head_sha == f"{3:040x}"
    assert capped[1].head_sha == f"{4:040x}"
    assert len(record.capped_snapshots(10)) == 5
