"""Tests for GitHub REST client."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from bot0_gitcode_sync.github_client import GitHubSyncClient


def test_merge_pull_request_returns_true_on_200() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        200,
        json={"merged": True, "sha": "abc123"},
        request=httpx.Request("PUT", "https://api.github.com/repos/org/repo/pulls/42/merge"),
    )
    client._http.put = MagicMock(return_value=response)  # type: ignore[method-assign]
    assert client.merge_pull_request("org/repo", 42) == "merge"
    client._http.put.assert_called_once_with(
        "/repos/org/repo/pulls/42/merge",
        json={"merge_method": "merge"},
    )
    client.close()


def test_merge_pull_request_treats_405_as_success_when_already_merged() -> None:
    client = GitHubSyncClient("token")
    merge_response = httpx.Response(
        405,
        request=httpx.Request("PUT", "https://api.github.com/repos/org/repo/pulls/42/merge"),
        json={"message": "Pull Request is not mergeable"},
    )
    client._http.put = MagicMock(return_value=merge_response)  # type: ignore[method-assign]
    client.get_pull_request = MagicMock(  # type: ignore[method-assign]
        return_value={"merged": True, "state": "closed"}
    )
    assert client.merge_pull_request("org/repo", 42) == "merge"
    client.close()


def test_merge_pull_request_falls_back_to_squash_after_merge_405() -> None:
    client = GitHubSyncClient("token")
    merge_fail = httpx.Response(
        405,
        request=httpx.Request("PUT", "https://api.github.com/repos/org/repo/pulls/42/merge"),
        json={"message": "Merge commits are not allowed on this repository."},
    )
    squash_ok = httpx.Response(
        200,
        json={"merged": True, "sha": "abc123"},
        request=httpx.Request("PUT", "https://api.github.com/repos/org/repo/pulls/42/merge"),
    )
    client._http.put = MagicMock(side_effect=[merge_fail, squash_ok])  # type: ignore[method-assign]
    client.get_pull_request = MagicMock(  # type: ignore[method-assign]
        return_value={"merged": False, "state": "open"}
    )

    assert client.merge_pull_request("org/repo", 42, fallback_merge_method="squash") == "squash"

    assert client._http.put.call_count == 2
    client._http.put.assert_any_call(
        "/repos/org/repo/pulls/42/merge",
        json={"merge_method": "merge"},
    )
    client._http.put.assert_any_call(
        "/repos/org/repo/pulls/42/merge",
        json={"merge_method": "squash"},
    )
    client.close()


def test_create_pull_request_returns_number() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        201,
        json={"number": 99},
        request=httpx.Request("POST", "https://api.github.com/repos/org/repo/pulls"),
    )
    client._http.post = MagicMock(return_value=response)  # type: ignore[method-assign]
    assert client.create_pull_request(
        "org/repo",
        title="title",
        body="body",
        head="feature",
        base="main",
    ) == 99
    client._http.post.assert_called_once_with(
        "/repos/org/repo/pulls",
        json={
            "title": "title",
            "head": "feature",
            "body": "body",
            "base": "main",
            "maintainer_can_modify": False,
        },
    )
    client.close()


def test_merge_pull_request_single_method_no_fallback() -> None:
    client = GitHubSyncClient("token")
    merge_fail = httpx.Response(
        405,
        request=httpx.Request("PUT", "https://api.github.com/repos/org/repo/pulls/42/merge"),
        json={"message": "not mergeable"},
    )
    client._http.put = MagicMock(return_value=merge_fail)  # type: ignore[method-assign]
    client.get_pull_request = MagicMock(  # type: ignore[method-assign]
        return_value={"merged": False, "state": "open"}
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.merge_pull_request_single_method("org/repo", 42, merge_method="merge")

    assert client._http.put.call_count == 1
    client.close()


def test_delete_branch_treats_404_as_success() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        404,
        request=httpx.Request("DELETE", "https://api.github.com/repos/org/repo/git/refs/heads/x"),
    )
    client._http.delete = MagicMock(return_value=response)  # type: ignore[method-assign]
    assert client.delete_branch("org/repo", "feature") is True
    client.close()


def test_delete_branch_encodes_slashes_in_branch_name() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        204,
        request=httpx.Request(
            "DELETE",
            "https://api.github.com/repos/org/repo/git/refs/heads%2Ffeat%2Fx",
        ),
    )
    client._http.delete = MagicMock(return_value=response)  # type: ignore[method-assign]
    assert client.delete_branch("org/repo", "feat/x") is True
    client._http.delete.assert_called_once_with(
        "/repos/org/repo/git/refs/heads%2Ffeat%2Fx"
    )
    client.close()


def test_delete_branch_treats_missing_reference_422_as_success() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        422,
        request=httpx.Request("DELETE", "https://api.github.com/repos/org/repo/git/refs/heads/x"),
        json={"message": "Reference does not exist"},
    )
    client._http.delete = MagicMock(return_value=response)  # type: ignore[method-assign]
    assert client.delete_branch("org/repo", "feature") is True
    client.close()


def test_delete_branch_raises_on_other_422() -> None:
    client = GitHubSyncClient("token")
    response = httpx.Response(
        422,
        request=httpx.Request("DELETE", "https://api.github.com/repos/org/repo/git/refs/heads/x"),
        json={"message": "Cannot delete the default branch"},
    )
    client._http.delete = MagicMock(return_value=response)  # type: ignore[method-assign]
    with pytest.raises(httpx.HTTPStatusError):
        client.delete_branch("org/repo", "feature")
    client.close()


def test_github_sync_client_accepts_token_provider() -> None:
    calls: list[str] = []

    def provider() -> str:
        calls.append("called")
        return "provider-token"

    client = GitHubSyncClient(provider)
    request = httpx.Request("GET", "https://api.github.com/rate_limit")
    # Exercise the same hook httpx will call
    for hook in client._http.event_hooks["request"]:
        hook(request)
    assert request.headers["Authorization"] == "Bearer provider-token"
    assert calls == ["called"]
    client.close()


def test_context_manager_and_split_repo() -> None:
    with GitHubSyncClient("token") as client:
        assert client.split_repo("org/repo") == ("org", "repo")
        with pytest.raises(ValueError, match="invalid github_repo"):
            client.split_repo("no-slash")


def test_http_error_detail_and_response_message() -> None:
    request = httpx.Request("GET", "https://api.github.com/x")
    response = httpx.Response(
        422,
        request=request,
        json={"message": "Validation Failed", "errors": [{"code": "invalid"}]},
    )
    exc = httpx.HTTPStatusError("boom", request=request, response=response)
    detail = GitHubSyncClient.http_error_detail(exc)
    assert "Validation Failed" in detail
    assert "errors=" in detail

    plain = httpx.Response(500, request=request, text="not-json")
    assert GitHubSyncClient._response_json_message(plain, fallback="fb") == "not-json"

    class _NoResponse:
        response = None

        def __str__(self) -> str:
            return "no-response"

    assert GitHubSyncClient.http_error_detail(_NoResponse()) == "no-response"  # type: ignore[arg-type]


def test_head_sha_from_pr_and_empty_mutations() -> None:
    assert GitHubSyncClient.head_sha_from_pr({"head": {"sha": "abc123"}}) == "abc123"
    assert GitHubSyncClient.head_sha_from_pr({}) is None

    client = GitHubSyncClient("token")
    client._http.patch = MagicMock()  # type: ignore[method-assign]
    client._http.post = MagicMock()  # type: ignore[method-assign]
    client.update_pull_request("org/repo", 1)
    client._http.patch.assert_not_called()
    assert client.add_labels("org/repo", 1, []) == []
    client._http.post.assert_not_called()
    client.close()


def test_repo_owner_and_parent_helpers() -> None:
    client = GitHubSyncClient("token")
    req = httpx.Request("GET", "https://api.github.com/repos/org/repo")
    client._http.get = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            httpx.Response(
                200,
                json={"owner": {"login": "org"}, "parent": {"full_name": "up/repo"}},
                request=req,
            ),
            httpx.Response(
                200,
                json={"owner": {"login": "org"}, "parent": {"full_name": "up/repo"}},
                request=req,
            ),
            httpx.Response(200, json={"owner": {}, "parent": {}}, request=req),
            httpx.Response(200, json={"owner": {"login": "org"}, "parent": {}}, request=req),
        ]
    )
    assert client.get_repo("org/repo")["owner"]["login"] == "org"
    assert client.repo_owner_login("org/repo") == "org"
    with pytest.raises(ValueError, match="unable to resolve owner login"):
        client.repo_owner_login("org/repo")
    assert client.repo_parent_full_name("org/repo") == ""
    client.close()


def test_branch_pr_comment_and_compare_helpers() -> None:
    client = GitHubSyncClient("token")

    def _resp(status: int, *, json_data=None, text: str = "") -> httpx.Response:
        kwargs: dict = {"request": httpx.Request("GET", "https://api.github.com/x")}
        if json_data is not None:
            kwargs["json"] = json_data
        elif text:
            kwargs["text"] = text
        return httpx.Response(status, **kwargs)

    client._http.get = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            _resp(404),  # branch_exists missing
            _resp(200, json_data={}),  # branch_exists present
            _resp(404),  # get_branch_sha missing
            _resp(200, json_data={"commit": {"sha": "abc123"}}),  # get_branch_sha
            _resp(200, json_data=[{"number": 9}]),  # find_pr
            _resp(200, json_data=[]),  # find_pr empty
            _resp(404),  # repo_exists missing
            _resp(200, json_data={"id": 1}),  # repo_exists
            _resp(200, json_data={"state": "open", "merged": False}),
            _resp(200, json_data={"state": "open", "merged": False}),
            _resp(200, json_data={"ahead_by": 3}),
            _resp(404),
            _resp(200, json_data=[{"id": 1}, {"id": 2}]),
            _resp(200, json_data=[]),
        ]
    )
    client._http.post = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            _resp(201, json_data={"id": 55}),
            _resp(200, json_data=[{"name": "merged"}, {"name": ""}]),
            _resp(201, json_data={"full_name": "org/fork"}),
        ]
    )
    client._http.patch = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            _resp(200, json_data={"state": "closed"}),
            _resp(200, json_data={"title": "t"}),
        ]
    )

    assert client.branch_exists("org/repo", "missing") is False
    assert client.branch_exists("org/repo", "main") is True
    assert client.get_branch_sha("org/repo", "gone") is None
    assert client.get_branch_sha("org/repo", "main") == "abc123"
    assert client.find_pull_request_by_head("org/repo", "org:feat") == 9
    assert client.find_pull_request_by_head("org/repo", "org:none") is None
    assert client.repo_exists("missing/repo") is False
    assert client.repo_exists("org/repo") is True
    assert client.get_pr_state("org/repo", 1) == "open"
    assert client.is_pr_open("org/repo", 1) is True
    assert client.commits_ahead("org/repo", base="main", head="feat") == 3
    assert client.commits_ahead("org/repo", base="main", head="gone") == 0
    assert len(client.list_issue_comments("org/repo", 1)) == 2
    assert client.create_pr_comment("org/repo", 1, "hi", in_reply_to=3) == 55
    assert client.add_labels("org/repo", 1, ["merged"]) == ["merged"]
    assert client.create_fork("up/repo", organization="org", name="fork")["full_name"] == "org/fork"
    client.close_pull_request("org/repo", 1)
    client.update_pull_request("org/repo", 1, title="t", body="b")
    client.close()
