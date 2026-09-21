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


def test_list_merge_request_comments_keeps_only_newest_when_max_comments_set() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client.request.return_value = [
        {"id": 1, "body": "old", "created_at": "2026-01-01T00:00:00Z", "user": {"login": "a"}},
        {"id": 2, "body": "mid", "created_at": "2026-01-02T00:00:00Z", "user": {"login": "a"}},
        {"id": 3, "body": "new", "created_at": "2026-01-03T00:00:00Z", "user": {"login": "a"}},
    ]

    comments = list_merge_request_comments(
        client,
        owner="org",
        repo="mirror",
        mr_number=1,
        include_issue_comments=False,
        max_comments=2,
    )
    assert [c.comment_id for c in comments] == ["3", "2"]


def test_list_merge_request_comments_limits_discussion_pages_when_max_comments_set() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    discussion_calls = {"n": 0}

    def request(method, path, params=None):  # noqa: ANN001
        if "discussions" in str(path):
            discussion_calls["n"] += 1
            # Would paginate forever if end_id kept advancing without a page cap.
            return {
                "data": [
                    {
                        "id": "d1",
                        "notes": [
                            {
                                "id": 101,
                                "body": "note",
                                "created_at": "2026-01-03T00:00:00Z",
                                "author": {"username": "alice"},
                            }
                        ],
                    }
                ],
                "end_id": "next-page",
            }
        return []

    client.request.side_effect = request

    comments = list_merge_request_comments(
        client,
        owner="org",
        repo="mirror",
        mr_number=1,
        include_issue_comments=False,
        max_comments=10,
    )
    assert discussion_calls["n"] == 1
    assert any(c.comment_id == "101" for c in comments)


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


def test_fetch_pull_comments_requests_newest_first_direction() -> None:
    """page 1 must hold the NEWEST comments so 100+ comment MRs stay fresh."""
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client.request.return_value = []

    list_merge_request_comments(
        client,
        owner="org",
        repo="mirror",
        mr_number=1588,
        include_issue_comments=False,
    )

    pull_calls = [
        call for call in client.request.call_args_list
        if "discussions" not in str(call.args[1])
    ]
    assert pull_calls, "expected pulls comments requests"
    for call in pull_calls:
        params = call.kwargs["params"]
        assert params["direction"] == "desc", params
        assert params["per_page"] == 100
