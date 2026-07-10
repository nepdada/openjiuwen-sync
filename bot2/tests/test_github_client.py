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
