"""Tests for Bot4 GitCode open-PR event parsing."""

from __future__ import annotations

from bot4_pr_sync.events import parse_open_pr_event


def test_parse_open_mr_webhook() -> None:
    payload = {
        "object_kind": "merge_request",
        "action": "open",
        "repository": {"full_name": "openJiuwen/test-sync"},
        "object_attributes": {
            "action": "open",
            "state": "opened",
            "iid": 12,
            "title": "Add feature",
            "description": "hello",
            "source_branch": "feat/x",
            "target_branch": "main",
            "last_commit": {"id": "abc1234deadbeef"},
            "labels": [{"name": "openJiuwen-cla/yes"}],
        },
    }
    event = parse_open_pr_event(payload)
    assert event is not None
    assert event.gitcode_owner == "openJiuwen"
    assert event.gitcode_repo == "test-sync"
    assert event.merge_request_id == 12
    assert event.target_branch == "main"
    assert "openJiuwen-cla/yes" in event.labels


def test_skip_merged_webhook() -> None:
    payload = {
        "object_kind": "merge_request",
        "object_attributes": {
            "action": "merge",
            "state": "merged",
            "iid": 3,
            "target_branch": "main",
        },
        "repository": {"full_name": "openJiuwen/test-sync"},
    }
    assert parse_open_pr_event(payload) is None


def test_skip_close_when_already_merged() -> None:
    """Merge disguised as close stays with Bot0 — Bot4 must ignore it."""
    payload = {
        "object_kind": "merge_request",
        "object_attributes": {
            "action": "close",
            "state": "merged",
            "iid": 4,
            "merged": True,
            "merged_at": "2026-07-24T00:00:00Z",
            "target_branch": "main",
        },
        "repository": {"full_name": "openJiuwen/test-sync"},
    }
    assert parse_open_pr_event(payload) is None


def test_parse_close_webhook() -> None:
    payload = {
        "object_kind": "merge_request",
        "action": "close",
        "repository": {"full_name": "openJiuwen/test-sync"},
        "object_attributes": {
            "action": "close",
            "state": "closed",
            "iid": 15,
            "title": "Abandoned",
            "description": "bye",
            "source_branch": "feat/y",
            "target_branch": "main",
            "last_commit": {"id": "abc1234deadbeef"},
        },
    }
    event = parse_open_pr_event(payload)
    assert event is not None
    assert event.action in {"close", "closed"}
    assert event.state == "closed"
    assert event.merge_request_id == 15
    assert event.is_cleanup is True


def test_parse_reports_missing_iid_reason() -> None:
    payload = {
        "object_kind": "merge_request",
        "action": "open",
        "object_attributes": {"action": "open", "state": "opened"},
        "repository": {"full_name": "openJiuwen/test-sync"},
    }
    reasons: list[str] = []
    assert parse_open_pr_event(payload, reason_out=reasons) is None
    assert reasons
    assert "merge_request_id missing" in reasons[0]


def test_parse_top_level_number_fallback() -> None:
    payload = {
        "object_kind": "merge_request",
        "action": "open",
        "number": 67,
        "object_attributes": {
            "action": "open",
            "state": "opened",
            "title": "x",
            "source_branch": "feat/x",
            "target_branch": "main",
        },
        "project": {"path_with_namespace": "openJiuwen/test-sync"},
    }
    event = parse_open_pr_event(payload)
    assert event is not None
    assert event.merge_request_id == 67
