"""Tests for GitHub REST client."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx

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
