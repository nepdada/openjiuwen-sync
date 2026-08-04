"""GitHub fork repo helper tests."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx

from bot4_pr_sync.github_fork_repo import (
    ensure_github_fork_repo,
    github_pr_head_from_fork,
    verify_fork_belongs_to_upstream,
)


def test_github_pr_head_from_fork() -> None:
    client = MagicMock()
    client.repo_owner_login.return_value = "ForkOwner"
    assert github_pr_head_from_fork(client, "fork/r", "sync/pr-1") == "ForkOwner:sync/pr-1"


def test_ensure_github_fork_repo_noop_when_exists() -> None:
    client = MagicMock()
    client.repo_exists.return_value = True
    assert (
        ensure_github_fork_repo(
            client, upstream_repo="up/r", fork_repo="fork/r"
        )
        is False
    )
    client.create_fork.assert_not_called()


def test_ensure_github_fork_repo_creates() -> None:
    client = MagicMock()
    client.repo_exists.return_value = False
    client.create_fork.return_value = {"full_name": "fork/r"}
    assert (
        ensure_github_fork_repo(
            client, upstream_repo="up/r", fork_repo="fork/r"
        )
        is True
    )
    client.create_fork.assert_called_once_with(
        "up/r", organization="fork", name="r"
    )


def test_ensure_github_fork_repo_tolerates_race() -> None:
    client = MagicMock()
    client.repo_exists.side_effect = [False, True]
    response = httpx.Response(
        422,
        request=httpx.Request("POST", "https://api.github.com/x"),
        json={"message": "already exists"},
    )
    client.create_fork.side_effect = httpx.HTTPStatusError(
        "exists", request=response.request, response=response
    )
    assert (
        ensure_github_fork_repo(
            client, upstream_repo="up/r", fork_repo="fork/r"
        )
        is False
    )


def test_ensure_github_fork_repo_reraises_other_errors() -> None:
    client = MagicMock()
    client.repo_exists.return_value = False
    response = httpx.Response(
        403,
        request=httpx.Request("POST", "https://api.github.com/x"),
        json={"message": "forbidden"},
    )
    client.create_fork.side_effect = httpx.HTTPStatusError(
        "forbidden", request=response.request, response=response
    )
    try:
        ensure_github_fork_repo(client, upstream_repo="up/r", fork_repo="fork/r")
        raise AssertionError("expected raise")
    except httpx.HTTPStatusError:
        pass


def test_verify_fork_belongs_to_upstream() -> None:
    client = MagicMock()
    client.repo_parent_full_name.return_value = ""
    verify_fork_belongs_to_upstream(
        client, upstream_repo="up/r", fork_repo="fork/r"
    )
    client.repo_parent_full_name.return_value = "other/r"
    verify_fork_belongs_to_upstream(
        client, upstream_repo="up/r", fork_repo="fork/r"
    )
    client.repo_parent_full_name.return_value = "UP/R"
    verify_fork_belongs_to_upstream(
        client, upstream_repo="up/r", fork_repo="fork/r"
    )
