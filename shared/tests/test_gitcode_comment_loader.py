from unittest.mock import MagicMock

from shared.gitcode_comments.loader import (
    _is_soft_comment_fetch_error,
    list_merge_request_comments,
)


def test_soft_comment_fetch_error_detects_429_and_404() -> None:
    assert _is_soft_comment_fetch_error(
        Exception(
            '{"error_code":429,"error_message":"429 The number of times the user '
            'invokes this API is too large."}'
        )
    )
    assert _is_soft_comment_fetch_error(
        Exception('{"error_code":404,"error_message":"Issue Not Found"}')
    )


def test_list_merge_request_comments_skips_issues_when_disabled() -> None:
    client = MagicMock()
    client.request.return_value = []
    client.base_url = "https://api.gitcode.com/api/v5"

    list_merge_request_comments(
        client,
        owner="org",
        repo="mirror",
        mr_number=1,
        include_issue_comments=False,
    )
    client.issues.list_comments.assert_not_called()


def test_list_merge_request_comments_soft_fails_issue_429() -> None:
    client = MagicMock()
    client.issues.list_comments.side_effect = Exception(
        '{"error_code":429,"error_message":"429 too large"}'
    )
    client.request.return_value = [
        {"id": 9, "body": "from pulls", "user": {"login": "alice"}},
    ]
    client.base_url = "https://api.gitcode.com/api/v5"

    comments = list_merge_request_comments(
        client,
        owner="org",
        repo="mirror",
        mr_number=1,
        include_issue_comments=True,
    )
    assert any(item.comment_id == "9" for item in comments)
