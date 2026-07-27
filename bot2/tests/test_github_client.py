from unittest.mock import MagicMock, patch

import httpx

from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient


def test_is_pr_open_true_when_state_open() -> None:
    client = GitHubWritebackClient("token")
    try:
        with patch.object(client, "get_pull_request", return_value={"state": "open"}):
            assert client.is_pr_open("acme/demo", 1) is True
    finally:
        client.close()


def test_is_pr_open_false_when_state_closed() -> None:
    client = GitHubWritebackClient("token")
    try:
        with patch.object(client, "get_pull_request", return_value={"state": "closed"}):
            assert client.is_pr_open("acme/demo", 1) is False
    finally:
        client.close()


def test_is_pr_open_true_on_github_lookup_failure() -> None:
    client = GitHubWritebackClient("token")
    try:
        response = httpx.Response(404, request=MagicMock())
        with patch.object(
            client,
            "get_pull_request",
            side_effect=httpx.HTTPStatusError("not found", request=MagicMock(), response=response),
        ):
            assert client.is_pr_open("acme/demo", 1) is True
    finally:
        client.close()


def test_is_pr_closed_only_when_explicitly_closed() -> None:
    client = GitHubWritebackClient("token")
    try:
        with patch.object(client, "get_pull_request", return_value={"state": "closed"}):
            assert client.is_pr_closed("acme/demo", 1) is True
        with patch.object(client, "get_pull_request", return_value={"state": "open"}):
            assert client.is_pr_closed("acme/demo", 1) is False
        with patch.object(client, "get_pull_request", side_effect=RuntimeError("network")):
            assert client.is_pr_closed("acme/demo", 1) is False
    finally:
        client.close()


def test_create_pr_comment_supports_in_reply_to() -> None:
    client = GitHubWritebackClient("token")
    request = httpx.Request("POST", "https://api.github.com/repos/acme/demo/issues/7/comments")
    response = httpx.Response(201, json={"id": 999}, request=request)
    try:
        with patch.object(client._http, "post", return_value=response) as post:
            comment_id = client.create_pr_comment(
                "acme/demo",
                7,
                "reply body",
                in_reply_to=12345,
            )
        assert comment_id == 999
        post.assert_called_once()
        assert post.call_args.kwargs["json"] == {"body": "reply body", "in_reply_to": 12345}
    finally:
        client.close()


def test_list_issue_comments_newest_limit_keeps_latest_when_api_is_ascending() -> None:
    """GitHub issue-comment list ignores sort/direction and returns oldest-first.

    newest_limit must still return the newest N, not the first N of the asc stream.
    """
    client = GitHubWritebackClient("token")
    all_comments = [
        {"id": i, "created_at": f"2026-01-{i:02d}T00:00:00Z", "body": f"c{i}"}
        for i in range(1, 15)
    ]

    def fake_get(path: str, params=None):  # noqa: ANN001
        assert "issues/83/comments" in path
        page = int((params or {}).get("page") or 1)
        per_page = int((params or {}).get("per_page") or 100)
        start = (page - 1) * per_page
        batch = all_comments[start : start + per_page]
        request = httpx.Request("GET", f"https://api.github.com{path}")
        return httpx.Response(200, json=batch, request=request)

    try:
        with patch.object(client._http, "get", side_effect=fake_get):
            got = client.list_issue_comments("acme/demo", 83, newest_limit=10)
        assert [item["id"] for item in got] == list(range(5, 15))
    finally:
        client.close()


def test_list_issue_comments_newest_limit_paginates_ascending_pages() -> None:
    client = GitHubWritebackClient("token")
    pages = {
        1: [{"id": i} for i in range(1, 101)],
        2: [{"id": i} for i in range(101, 106)],
    }

    def fake_get(path: str, params=None):  # noqa: ANN001
        page = int((params or {}).get("page") or 1)
        request = httpx.Request("GET", f"https://api.github.com{path}")
        return httpx.Response(200, json=pages.get(page, []), request=request)

    try:
        with patch.object(client._http, "get", side_effect=fake_get) as get:
            got = client.list_issue_comments("acme/demo", 1, newest_limit=3)
        assert [item["id"] for item in got] == [103, 104, 105]
        assert get.call_count == 2
    finally:
        client.close()
