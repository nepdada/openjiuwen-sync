"""Extra webhook helper / parser coverage."""

from __future__ import annotations

import hashlib
import hmac
import json

from bot2_ci_writeback.webhook import (
    ScheduledWork,
    _classify_gitcode_note_action,
    _comment_body_from_webhook_payload,
    classify_webhook_path,
    is_github_comment_created_event,
    is_github_review_submitted_event,
    is_self_sync_webhook_payload,
    parse_gitcode_mr_target,
    parse_gitcode_note_mutation,
    parse_github_comment_mutation,
    parse_github_pr_target,
    verify_gitcode_secret,
    verify_github_signature,
)


def test_scheduled_work_factories() -> None:
    assert ScheduledWork.github_comment(
        source="gh",
        github_repo="a/b",
        github_pr=1,
        action="edited",
        github_comment_id=9,
        comment_body="x",
        comment_author="u",
        is_review_comment=True,
    ).kind == "github_comment"
    assert ScheduledWork.gitcode_note(
        source="gc",
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=2,
        action="deleted",
        gitcode_note_id="n1",
        comment_body="bye",
    ).gitcode_note_id == "n1"


def test_parse_github_pr_target_edge_cases() -> None:
    assert parse_github_pr_target({}) is None
    assert parse_github_pr_target({"repository": {}}) is None
    assert parse_github_pr_target(
        {"repository": {"full_name": "a/b"}, "pull_request": {"number": "x"}}
    ) is None
    assert parse_github_pr_target(
        {"repository": {"full_name": "a/b"}, "issue": {"pull_request": {}, "number": None}}
    ) is None
    assert parse_github_pr_target(
        {"repository": {"full_name": "a/b"}, "issue": {"pull_request": {}, "number": "bad"}}
    ) is None


def test_parse_gitcode_mr_target_variants() -> None:
    assert parse_gitcode_mr_target({"project": {"path_with_namespace": "alone"}}) is None
    assert parse_gitcode_mr_target(
        {"project": {"pathWithNamespace": " / "}, "merge_request": {"iid": 1}}
    ) is None
    assert parse_gitcode_mr_target(
        {
            "repository": {"full_name": "o/r"},
            "object_attributes": {"merge_request": {"number": 8}},
        }
    ) == ("o", "r", 8)
    assert parse_gitcode_mr_target(
        {"project": {"path_with_namespace": "o/r"}, "merge_request": {"iid": "x"}}
    ) is None


def test_verify_signatures() -> None:
    body = b'{"ok":true}'
    assert verify_github_signature(body, signature_header="", secret="") is True
    assert verify_github_signature(body, signature_header="md5=x", secret="s") is False
    digest = hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert verify_github_signature(body, signature_header=f"sha256={digest}", secret="s")
    assert verify_gitcode_secret(
        header_token="s", signature_header="", body=body, secret="s"
    )
    assert verify_gitcode_secret(
        header_token="", signature_header=f"sha256={digest}", body=body, secret="s"
    )
    assert verify_gitcode_secret(
        header_token="", signature_header="", body=body, secret=""
    )


def test_classify_and_event_helpers() -> None:
    assert classify_webhook_path("/webhook") == "gitcode"
    assert classify_webhook_path("/healthz") == "health"
    assert is_github_comment_created_event("push", {}) is False
    assert is_github_comment_created_event("issue_comment", {"action": "created"})
    assert is_github_review_submitted_event("issue_comment", {}) is False
    assert is_github_review_submitted_event(
        "pull_request_review", {"action": "submitted"}
    )


def test_parse_github_comment_mutation_review_submission() -> None:
    mut = parse_github_comment_mutation(
        "pull_request_review",
        {
            "action": "submitted",
            "repository": {"full_name": "a/b"},
            "pull_request": {"number": 3},
            "review": {"id": 99, "body": "LGTM", "user": {"login": "rev"}},
        },
    )
    assert mut is not None
    assert mut["is_review_submission"] is True
    assert mut["github_comment_id"] == 99
    assert parse_github_comment_mutation(
        "pull_request_review",
        {
            "action": "submitted",
            "repository": {"full_name": "a/b"},
            "pull_request": {"number": 3},
            "review": "bad",
        },
    ) is None
    assert parse_github_comment_mutation(
        "issue_comment",
        {
            "action": "opened",
            "repository": {"full_name": "a/b"},
            "issue": {"number": 1, "pull_request": {}},
        },
    ) is None
    assert parse_github_comment_mutation(
        "issue_comment",
        {
            "action": "edited",
            "repository": {"full_name": "a/b"},
            "issue": {"number": 1, "pull_request": {}},
            "comment": "bad",
        },
    ) is None
    assert parse_github_comment_mutation(
        "issue_comment",
        {
            "action": "edited",
            "repository": {"full_name": "a/b"},
            "issue": {"number": 1, "pull_request": {}},
            "comment": {"id": "x"},
        },
    ) is None


def test_classify_gitcode_note_action_and_body() -> None:
    assert _classify_gitcode_note_action({"action": "destroy"}) == "deleted"
    assert _classify_gitcode_note_action({"action": "edit"}) == "edited"
    assert _classify_gitcode_note_action({"action": "note"}) == "created"
    assert _comment_body_from_webhook_payload({}) == ""
    assert _comment_body_from_webhook_payload(
        {"object_attributes": {"body": "  hi  "}}
    ) == "  hi  "
    assert is_self_sync_webhook_payload(b"not-json bot2-ci-writeback")
    assert not is_self_sync_webhook_payload(b"[]")
    assert not is_self_sync_webhook_payload(json.dumps({"comment": {"body": ""}}).encode())


def test_parse_gitcode_note_mutation_missing_attrs() -> None:
    assert parse_gitcode_note_mutation(
        {"project": {"path_with_namespace": "o/r"}, "merge_request": {"iid": 1}}
    ) is None
    assert parse_gitcode_note_mutation(
        {
            "project": {"path_with_namespace": "o/r"},
            "merge_request": {"iid": 1},
            "comment": {"note": "x"},
        }
    ) is None
