"""Tests for GitHub fork repo helpers."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx

from bot0_gitcode_sync.github_fork_repo import (
    ensure_github_fork_repo,
    github_pr_head_from_fork,
)


def test_github_pr_head_from_fork() -> None:
    client = MagicMock()
    client.repo_owner_login.return_value = "OpenJiuwenAI"
    assert github_pr_head_from_fork(
        client,
        "openjiuwenai/bot0-branches-test-sync",
        "gitcode-mr-1-abc123d",
    ) == "OpenJiuwenAI:gitcode-mr-1-abc123d"


def test_ensure_github_fork_repo_noop_when_exists() -> None:
    client = MagicMock()
    client.repo_exists.return_value = True
    created = ensure_github_fork_repo(
        client,
        upstream_repo="openJiuwen-ai/test-sync",
        fork_repo="openJiuwen-bot/bot0-branches",
    )
    assert created is False
    client.create_fork.assert_not_called()


def test_ensure_github_fork_repo_creates_when_missing() -> None:
    client = MagicMock()
    client.repo_exists.return_value = False
    client.create_fork.return_value = {"full_name": "openJiuwen-bot/bot0-branches"}
    created = ensure_github_fork_repo(
        client,
        upstream_repo="openJiuwen-ai/test-sync",
        fork_repo="openJiuwen-bot/bot0-branches",
    )
    assert created is True
    client.create_fork.assert_called_once_with(
        "openJiuwen-ai/test-sync",
        organization="openJiuwen-bot",
        name="bot0-branches",
    )


def test_ensure_github_fork_repo_tolerates_already_exists() -> None:
    client = MagicMock()
    client.repo_exists.side_effect = [False, True]
    response = httpx.Response(
        422,
        request=httpx.Request("POST", "https://api.github.com/x"),
        json={"message": "already exists"},
    )
    client.create_fork.side_effect = httpx.HTTPStatusError(
        "exists",
        request=response.request,
        response=response,
    )
    created = ensure_github_fork_repo(
        client,
        upstream_repo="openJiuwen-ai/test-sync",
        fork_repo="openJiuwen-bot/bot0-branches",
    )
    assert created is False
