"""Tests for merge_event_from_pull."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from bot0_gitcode_sync.models.events import (
    is_merged_pull,
    is_pull_merged_within,
    merge_event_from_pull,
    parse_merge_event,
)


FIXTURES = Path(__file__).parent / "fixtures"


def test_is_merged_pull() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    assert is_merged_pull(payload["object_attributes"]) is True
    assert is_merged_pull({"state": "open"}) is False


def test_merge_event_from_pull_requires_merge_sha() -> None:
    event = merge_event_from_pull(
        {"iid": 1, "state": "merged", "target_branch": "main"},
        gitcode_owner="org",
        gitcode_repo="repo",
    )
    assert event is None


def test_parse_ignores_update_on_already_merged_mr() -> None:
    """Issue-link / description edits keep state=merged but must not re-export."""
    payload = {
        "object_kind": "merge_request",
        "object_attributes": {
            "action": "update",
            "state": "merged",
            "iid": 2912,
            "target_branch": "master",
            "source_branch": "feat",
            "merge_commit_sha": "abc123def4567890abcdef1234567890abcdef12",
            "merged": True,
            "merged_at": "2026-06-26T10:00:00+08:00",
        },
        "project": {"path_with_namespace": "openJiuwen/jiuwen"},
    }
    assert parse_merge_event(payload) is None


def test_parse_accepts_explicit_merge_action() -> None:
    payload = json.loads((FIXTURES / "merge_request_merged.json").read_text())
    assert parse_merge_event(payload) is not None


def test_parse_accepts_close_when_merged() -> None:
    payload = {
        "object_kind": "merge_request",
        "object_attributes": {
            "action": "close",
            "state": "merged",
            "iid": 1,
            "target_branch": "main",
            "source_branch": "feat",
            "merge_commit_sha": "abc123def4567890abcdef1234567890abcdef12",
        },
        "project": {"path_with_namespace": "org/repo"},
    }
    assert parse_merge_event(payload) is not None


def test_is_pull_merged_within_age() -> None:
    now = datetime(2026, 7, 31, 12, 0, 0, tzinfo=timezone.utc)
    recent = {
        "state": "merged",
        "merged_at": "2026-07-31T10:00:00Z",
        "merged": True,
    }
    old = {
        "state": "merged",
        "merged_at": "2026-06-18T10:00:00Z",
        "merged": True,
    }
    assert is_pull_merged_within(recent, max_age_seconds=86400, now=now) is True
    assert is_pull_merged_within(old, max_age_seconds=86400, now=now) is False
    assert is_pull_merged_within(old, max_age_seconds=0, now=now) is True
    assert is_pull_merged_within(
        {"state": "merged", "merged": True},
        max_age_seconds=86400,
        now=now,
    ) is False
