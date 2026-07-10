"""Tests for merge_event_from_pull."""

from __future__ import annotations

import json
from pathlib import Path

from bot0_gitcode_sync.models.events import is_merged_pull, merge_event_from_pull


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
