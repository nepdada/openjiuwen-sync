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
