import hashlib
import hmac

from bot2_ci_writeback.webhook import (
    classify_webhook_path,
    is_github_comment_created_event,
    is_github_comment_mutation_event,
    is_github_review_submitted_event,
    normalize_webhook_path,
    parse_github_comment_mutation,
    verify_github_signature,
    verify_gitcode_secret,
)


def test_normalize_webhook_path() -> None:
    assert normalize_webhook_path("/github/webhook?x=1") == "/github/webhook"
    assert normalize_webhook_path("/") == "/"


def test_classify_webhook_path_supports_studio_prefix() -> None:
    assert classify_webhook_path("/gitcode/webhook") == "gitcode"
    assert classify_webhook_path("/github/webhook") == "github"
    assert classify_webhook_path("/bot2-studio/gitcode/webhook") == "gitcode"
    assert classify_webhook_path("/bot2-studio/github/webhook") == "github"
    assert classify_webhook_path("/bot2-studio/health") == "health"
    assert classify_webhook_path("/bot2/gitcode/webhook") == "gitcode"
    assert classify_webhook_path("/bot2/github/webhook") == "github"
    assert classify_webhook_path("/bot2/health") == "health"
    assert classify_webhook_path("/health") == "health"
    assert classify_webhook_path("/other") is None


def test_verify_github_signature() -> None:
    body = b'{"a":1}'
    secret = "s3cret"
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(
        body, signature_header=f"sha256={digest}", secret=secret
    )
    assert not verify_github_signature(
        body, signature_header="sha256=dead", secret=secret
    )
    assert verify_github_signature(body, signature_header="", secret="")


def test_verify_gitcode_token_header() -> None:
    assert verify_gitcode_secret(
        header_token="tok",
        signature_header="",
        body=b"{}",
        secret="tok",
    )


def test_is_github_comment_created_event() -> None:
    assert is_github_comment_created_event("issue_comment", {"action": "created"})
    assert not is_github_comment_created_event("issue_comment", {"action": "edited"})
    assert is_github_comment_created_event(
        "pull_request_review_comment", {"action": "created"}
    )


def test_is_github_review_submitted_event() -> None:
    assert is_github_review_submitted_event(
        "pull_request_review", {"action": "submitted"}
    )
    assert not is_github_review_submitted_event(
        "pull_request_review", {"action": "edited"}
    )
    assert is_github_comment_mutation_event(
        "pull_request_review", {"action": "submitted"}
    )


def test_parse_github_review_submitted_mutation() -> None:
    mut = parse_github_comment_mutation(
        "pull_request_review",
        {
            "action": "submitted",
            "repository": {"full_name": "acme/demo"},
            "pull_request": {"number": 44},
            "review": {
                "id": 4707478858,
                "body": "Ok",
                "user": {"login": "alice"},
            },
        },
    )
    assert mut is not None
    assert mut["is_review_submission"] is True
    assert mut["github_comment_id"] == 4707478858
    assert mut["action"] == "created"
    assert mut["github_repo"] == "acme/demo"
    assert mut["github_pr"] == 44


def test_parse_github_review_thread_mutation() -> None:
    from bot2_ci_writeback.webhook import (
        is_github_review_thread_event,
        parse_github_review_thread_mutation,
    )

    payload = {
        "action": "resolved",
        "repository": {"full_name": "acme/demo"},
        "pull_request": {"number": 12},
        "thread": {
            "node_id": "PRRT_kwDOABC",
            "comments": [{"id": 3590181680}],
        },
    }
    assert is_github_review_thread_event("pull_request_review_thread", payload)
    mut = parse_github_review_thread_mutation("pull_request_review_thread", payload)
    assert mut is not None
    assert mut["action"] == "resolved"
    assert mut["resolved"] is True
    assert mut["github_comment_id"] == 3590181680
    assert mut["thread_id"] == "PRRT_kwDOABC"
    assert mut["github_repo"] == "acme/demo"
    assert mut["github_pr"] == 12

    unresolved = dict(payload, action="unresolved")
    mut2 = parse_github_review_thread_mutation(
        "pull_request_review_thread", unresolved
    )
    assert mut2 is not None
    assert mut2["resolved"] is False


def test_is_self_sync_webhook_payload() -> None:
    from bot2_ci_writeback.webhook import is_self_sync_webhook_payload

    assert is_self_sync_webhook_payload(
        b'{"comment":{"body":"@a on GitHub:\\n\\nhi\\n<!-- bot2-github-comment-sync -->"}}'
    )
    assert not is_self_sync_webhook_payload(b'{"comment":{"body":"normal human note"}}')


def test_quoted_reverse_sync_comment_is_not_self_sync() -> None:
    from bot2_ci_writeback.webhook import is_self_sync_webhook_payload

    # Human quotes a GitHub→GitCode mirrored note; marker appears only in blockquote.
    body = (
        b'{"object_attributes":{"body":"'
        b'> @alice on GitHub:\\n'
        b'> \\n'
        b'> original text\\n'
        b'> <!-- bot2-github-comment-sync -->\\n'
        b'\\n'
        b'my reply about that'
        b'"}}'
    )
    assert not is_self_sync_webhook_payload(body)


def test_self_sync_still_detected_when_marker_outside_quotes() -> None:
    from bot2_ci_writeback.webhook import is_self_sync_webhook_payload

    body = (
        b'{"comment":{"body":"'
        b'@bob on GitHub:\\n\\n'
        b'hi\\n'
        b'<!-- bot2-github-comment-sync -->'
        b'"}}'
    )
    assert is_self_sync_webhook_payload(body)


def test_client_disconnect_errors_include_broken_pipe() -> None:
    from bot2_ci_writeback.webhook import _CLIENT_DISCONNECT_ERRORS

    assert BrokenPipeError in _CLIENT_DISCONNECT_ERRORS
    assert ConnectionResetError in _CLIENT_DISCONNECT_ERRORS
