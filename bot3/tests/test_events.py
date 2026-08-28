import pytest

from bot3_issue_sync.events import (
    IssueClosed,
    IssueCommentCreated,
    IssueCommentDeleted,
    IssueCommentUpdated,
    IssueOpened,
    IssueReopened,
    IssueUpdated,
    parse_gitcode_webhook,
)


def _issue_payload(action: str) -> dict[str, object]:
    return {
        "action": action,
        "repository": {"full_name": "acme/widgets"},
        "issue": {
            "id": 42,
            "number": 7,
            "title": "Widget is broken",
            "body": "Steps to reproduce",
            "html_url": "https://gitcode.com/acme/widgets/issues/7",
        },
    }


@pytest.mark.parametrize(
    ("action", "event_type"),
    [
        ("opened", IssueOpened),
        ("open", IssueOpened),
        ("updated", IssueUpdated),
        ("update", IssueUpdated),
        ("closed", IssueClosed),
        ("close", IssueClosed),
        ("reopened", IssueReopened),
        ("reopen", IssueReopened),
    ],
)
def test_parses_issue_actions(action: str, event_type: type[object]) -> None:
    event = parse_gitcode_webhook(
        _issue_payload(action),
        headers={"X-GitCode-Delivery": "delivery-1"},
    )

    assert isinstance(event, event_type)
    assert event.gitcode_repo == "acme/widgets"
    assert event.gitcode_issue_number == 7
    assert event.gitcode_issue_id == "42"
    assert event.title == "Widget is broken"
    assert event.body == "Steps to reproduce"
    assert event.html_url == "https://gitcode.com/acme/widgets/issues/7"
    assert event.delivery_id == "delivery-1"


@pytest.mark.parametrize(
    ("action", "event_type"),
    [
        ("created", IssueCommentCreated),
        ("note_create", IssueCommentCreated),
        ("edited", IssueCommentUpdated),
        ("deleted", IssueCommentDeleted),
        ("note_destroy", IssueCommentDeleted),
    ],
)
def test_parses_nested_comment_actions(
    action: str, event_type: type[object]
) -> None:
    payload = _issue_payload(action)
    payload["note"] = {
        "id": "note-9",
        "body": "A useful comment",
        "html_url": "https://gitcode.com/acme/widgets/issues/7#note_9",
    }

    event = parse_gitcode_webhook(payload)

    assert isinstance(event, event_type)
    assert event.gitcode_repo == "acme/widgets"
    assert event.gitcode_issue_number == 7
    assert event.gitcode_issue_id == "42"
    assert event.title == "Widget is broken"
    assert event.gitcode_comment_id == "note-9"
    assert event.comment_body == "A useful comment"
    assert event.comment_html_url.endswith("#note_9")


def test_parses_flat_comment_payload_and_payload_delivery_id() -> None:
    event = parse_gitcode_webhook(
        {
            "action": "comment_updated",
            "repo": "acme/widgets",
            "issue_number": "7",
            "issue_id": 42,
            "issue_title": "Widget is broken",
            "issue_body": "Steps to reproduce",
            "issue_html_url": "https://gitcode.com/acme/widgets/issues/7",
            "comment_id": 9,
            "comment_body": "Updated comment",
            "comment_html_url": "https://gitcode.com/acme/widgets/issues/7#note_9",
            "request_id": "request-1",
        }
    )

    assert isinstance(event, IssueCommentUpdated)
    assert event.gitcode_comment_id == "9"
    assert event.delivery_id == "request-1"


def test_ignores_top_level_object_id_for_delivery_id() -> None:
    payload = _issue_payload("opened")
    payload["id"] = 999

    event = parse_gitcode_webhook(payload)

    assert isinstance(event, IssueOpened)
    assert event.delivery_id is None


def test_returns_none_for_unsupported_event() -> None:
    assert parse_gitcode_webhook(_issue_payload("labeled")) is None


def test_returns_none_for_malformed_payload() -> None:
    assert parse_gitcode_webhook({"action": "opened", "issue": {"number": "nope"}}) is None


def test_parses_gitlab_style_issue_open_in_object_attributes() -> None:
    """GitCode issue hooks put action/iid under object_attributes (GitLab-like)."""
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello from gitcode",
                "description": "body text",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "open",
                "state": "opened",
                "author": {"username": "alice", "name": "Alice"},
            },
            "user": {"username": "editor-bob"},
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueOpened)
    assert event.gitcode_repo == "openJiuwen/test-sync"
    assert event.gitcode_issue_number == 3
    assert event.gitcode_issue_id == "301"
    assert event.title == "hello from gitcode"
    assert event.body == "body text"
    assert event.html_url.endswith("/issues/3")
    assert event.labels is None
    assert event.priority is None
    assert event.issue_type is None
    # Original issue author, not the webhook actor (editor-bob).
    assert event.gitcode_author == "@alice"


def test_issue_author_ignores_webhook_actor() -> None:
    """A label edit by another user must not change the mirrored issue author."""
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "old issue",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
                "author": {"username": "original-author"},
            },
            "user": {"username": "label-editor"},
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.gitcode_author == "@original-author"


def test_parses_closed_state_from_object_attributes() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "old closed issue",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
                "state": "closed",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.gitcode_closed is True


def test_parses_issue_labels_priority_and_type() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello from gitcode",
                "description": "body text",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "open",
                "priority": "P0",
                "issue_type": "缺陷",
            },
            "labels": [
                {"title": "api"},
                {"name": "urgent"},
                "plain-string",
            ],
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueOpened)
    assert event.labels == ("api", "urgent", "plain-string")
    assert event.priority == "P0"
    assert event.issue_type == "缺陷"
    assert event.security_hole is None


def test_parses_security_hole_and_confidential_visibility() -> None:
    hole_event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 401,
                "iid": 4,
                "title": "sec",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/4",
                "action": "open",
                "security_hole": "true",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )
    assert isinstance(hole_event, IssueOpened)
    assert hole_event.security_hole is True

    conf_event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 402,
                "iid": 5,
                "title": "sec2",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/5",
                "action": "open",
                "visibility_reason": "confidential",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )
    assert isinstance(conf_event, IssueOpened)
    assert conf_event.security_hole is True


def test_parses_confidential_issue_hook() -> None:
    """Real GitCode Confidential Issue Hook shape (no issue_type in payload)."""
    event = parse_gitcode_webhook(
        {
            "event_type": "confidential_issue",
            "object_kind": "issue",
            "object_attributes": {
                "iid": 2832,
                "id": 4210346,
                "title": "<安全漏洞>:test lxf",
                "description": "vuln body",
                "url": "https://gitcode.com/openJiuwen/jiuwenswarm/issues/2832",
                "action": "open",
                "state": "opened",
                "confidential": True,
            },
            "changes": {"confidential": {"current": True}},
            "project": {"path_with_namespace": "openJiuwen/jiuwenswarm"},
            "labels": [],
        },
        headers={
            "X-GitCode-Event": "Confidential Issue Hook",
            "X-GitCode-Delivery": "efc2a00a-178e-46d7-93b6-6e9a076985ce",
        },
    )
    assert isinstance(event, IssueOpened)
    assert event.gitcode_repo == "openJiuwen/jiuwenswarm"
    assert event.gitcode_issue_number == 2832
    assert event.security_hole is True
    assert event.issue_type is None
    assert event.delivery_id == "efc2a00a-178e-46d7-93b6-6e9a076985ce"


def test_parses_confidential_note_hook() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "note",
            "event_type": "confidential_note",
            "object_attributes": {
                "id": 182716402,
                "note": "welcome",
                "noteable_type": "Issue",
                "url": "https://gitcode.com/openJiuwen/jiuwenswarm/issues/2832#note_1",
            },
            "action": "create",
            "issue": {
                "id": 4210346,
                "iid": 2832,
                "title": "<安全漏洞>:test lxf",
                "description": "vuln body",
                "url": "https://gitcode.com/openJiuwen/jiuwenswarm/issues/2832",
                "confidential": True,
                "state": "opened",
            },
            "project": {"path_with_namespace": "openJiuwen/jiuwenswarm"},
        },
        headers={"X-GitCode-Event": "Confidential Note Hook"},
    )
    assert isinstance(event, IssueCommentCreated)
    assert event.gitcode_issue_number == 2832
    assert event.security_hole is True
    assert event.comment_body == "welcome"


def test_parses_priority_and_type_from_extend_attributes() -> None:
    """GitCode also ships extra fields in a top-level extend_attributes object."""
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
            },
            "extend_attributes": {"priority": 2, "issue_type": "task"},
            "labels": [],
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.labels == ()
    assert event.priority == "2"
    assert event.issue_type == "task"


def test_parses_nested_priority_and_issue_type_detail() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
                "priority": {"id": 3, "title": "致命"},
                "issue_type_detail": {"id": 9, "title": "缺陷"},
                "severity": "Major",
            },
            "labels": [],
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.priority == "致命"
    assert event.issue_type == "缺陷"


def test_parses_issue_type_from_changes_current() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
            },
            "changes": {
                "issue_type": {"previous": "需求", "current": "缺陷"},
                "priority": {"previous": 1, "current": 3},
            },
            "labels": [],
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.issue_type == "缺陷"
    assert event.priority == "3"

    event = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 301,
                "iid": 3,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "action": "update",
                "severity": "Critical",
            },
            "labels": [],
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueUpdated)
    assert event.priority == "Critical"
    assert event.issue_type is None


def test_parses_changed_fields_from_changes() -> None:
    """``changes`` names what actually changed; the top-level snapshot may be stale."""
    label_change = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 4273530,
                "iid": 57,
                "title": "[Doc]: test",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync2/issues/57",
                "action": "update",
                "severity": "严重",
                "category": "Documentation",
            },
            "changes": {
                "updated_at": {"previous": "t0", "current": "t1"},
                "enterprise_labels": {
                    "previous": [{"title": "documentation"}],
                    "current": [{"title": "feature"}, {"title": "documentation"}],
                },
            },
            "labels": [{"title": "feature"}, {"title": "documentation"}],
            "project": {"path_with_namespace": "openJiuwen/test-sync2"},
        }
    )
    assert isinstance(label_change, IssueUpdated)
    assert label_change.changed_fields == frozenset({"updated_at", "enterprise_labels"})

    priority_change = parse_gitcode_webhook(
        {
            "object_kind": "issue",
            "object_attributes": {
                "id": 4273530,
                "iid": 57,
                "title": "[Doc]: test",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync2/issues/57",
                "action": "update",
                "severity": "严重",
            },
            "changes": {"custom_issue_severity": {"previous": "未指定", "current": "严重"}},
            "labels": [{"title": "documentation"}],
            "project": {"path_with_namespace": "openJiuwen/test-sync2"},
        }
    )
    assert isinstance(priority_change, IssueUpdated)
    assert priority_change.changed_fields == frozenset({"custom_issue_severity"})

    opened = parse_gitcode_webhook(_issue_payload("opened"))
    assert isinstance(opened, IssueOpened)
    assert opened.changed_fields == frozenset()


def test_parses_gitlab_style_issue_note_create() -> None:
    event = parse_gitcode_webhook(
        {
            "object_kind": "note",
            "action": "create",
            "object_attributes": {
                "id": 99,
                "note": "a comment",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3#note_99",
                "noteable_type": "Issue",
            },
            "user": {"username": "bob"},
            "issue": {
                "id": 301,
                "iid": 3,
                "title": "hello from gitcode",
                "description": "body text",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
            "repository": {
                "name": "test-sync",
                "url": "git@gitcode.com:openJiuwen/test-sync.git",
                "homepage": "https://gitcode.com/openJiuwen/test-sync",
            },
        }
    )

    assert isinstance(event, IssueCommentCreated)
    assert event.gitcode_issue_number == 3
    assert event.gitcode_comment_id == "99"
    assert event.comment_body == "a comment"
    assert event.gitcode_comment_author == "@bob"


def test_note_uses_issue_author_for_issue_and_actor_for_comment() -> None:
    """Comment author = note user; issue author = parent issue's own author."""
    event = parse_gitcode_webhook(
        {
            "object_kind": "note",
            "action": "create",
            "object_attributes": {
                "id": 99,
                "note": "a comment",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3#note_99",
                "noteable_type": "Issue",
            },
            "user": {"username": "commenter"},
            "issue": {
                "id": 301,
                "iid": 3,
                "title": "hello",
                "description": "body",
                "url": "https://gitcode.com/openJiuwen/test-sync/issues/3",
                "author": {"username": "issue-owner"},
            },
            "project": {"path_with_namespace": "openJiuwen/test-sync"},
        }
    )

    assert isinstance(event, IssueCommentCreated)
    assert event.gitcode_comment_author == "@commenter"
    assert event.gitcode_author == "@issue-owner"


def test_skips_merge_request_note_even_when_object_kind_is_note() -> None:
    """PR/MR notes share object_kind=note; only Issue notes are in Bot3 scope."""
    # Include an ``issue``-shaped sibling so missing-parent alone is not why we skip.
    assert (
        parse_gitcode_webhook(
            {
                "object_kind": "note",
                "object_attributes": {
                    "id": 88,
                    "note": "review comment on MR",
                    "url": "https://gitcode.com/openJiuwen/test-sync/merge_requests/2#note_88",
                    "noteable_type": "MergeRequest",
                    "action": "create",
                },
                "merge_request": {
                    "id": 200,
                    "iid": 2,
                    "title": "a pr",
                    "description": "pr body",
                    "url": "https://gitcode.com/openJiuwen/test-sync/merge_requests/2",
                },
                "issue": {
                    "id": 200,
                    "iid": 2,
                    "title": "a pr",
                    "description": "pr body",
                    "url": "https://gitcode.com/openJiuwen/test-sync/merge_requests/2",
                },
                "project": {"path_with_namespace": "openJiuwen/test-sync"},
            }
        )
        is None
    )
