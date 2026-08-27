"""Tests for GitCode branch repo auto-fork."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot1_pr_mirror.branch_repo import (
    BranchRepoForkDeferred,
    clear_fork_cooldowns,
    ensure_branch_repo_forked,
)


@pytest.fixture(autouse=True)
def _clear_fork_cooldown_state() -> None:
    clear_fork_cooldowns()
    yield
    clear_fork_cooldowns()


def test_ensure_branch_repo_forked_noop_when_exists() -> None:
    client = MagicMock()
    client.repos.get.return_value = MagicMock(path="bot1-branches-test-sync")

    created = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="bot1-branches-test-sync",
    )

    assert created is False
    client.repos.fork.assert_not_called()


def test_ensure_branch_repo_forked_creates_from_gitcode_error_code_404() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError(
        '{"error_code":404,"error_message":"Project not found:openjiuwen-sync/bot1-branches-test-sync"}',
        status_code=400,
        payload={
            "error_code": 404,
            "error_message": "Project not found:openjiuwen-sync/bot1-branches-test-sync",
        },
    )
    client.repos.fork.return_value = MagicMock(path="bot1-branches-test-sync")

    created = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
    )

    assert created is True
    client.repos.fork.assert_called_once()


def test_ensure_branch_repo_forked_creates_from_target() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)
    client.repos.fork.return_value = MagicMock(path="bot1-branches-test-sync")

    created = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="bot1-branches-test-sync",
    )

    assert created is True
    client.repos.fork.assert_called_once_with(
        owner="openJiuwen",
        repo="test-sync",
        namespace="openJiuwen",
        path="bot1-branches-test-sync",
        name="bot1-branches-test-sync",
    )


def test_ensure_branch_repo_forked_tolerates_already_exists_when_get_still_missing() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError(
        "Project not found",
        status_code=400,
        payload={
            "error_code": 404,
            "error_message": "Project not found:openjiuwen-sync/bot1-branches-test-sync",
        },
    )
    client.repos.fork.side_effect = GitCodeHTTPStatusError(
        '{"error_code":422,"error_message":"Failed to create project:Project with same name or path in this namespace already exists"}',
        status_code=400,
        payload={
            "error_code": 422,
            "error_message": (
                "Failed to create project:Project with same name or path "
                "in this namespace already exists"
            ),
        },
    )

    created = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
    )

    assert created is False
    client.repos.fork.assert_called_once()

    created_again = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
    )

    assert created_again is False
    assert client.repos.fork.call_count == 1


def test_ensure_branch_repo_forked_tolerates_create_race() -> None:
    client = MagicMock()
    client.repos.get.side_effect = [
        GitCodeHTTPStatusError("missing", status_code=404),
        MagicMock(path="bot1-branches-test-sync"),
    ]
    client.repos.fork.side_effect = GitCodeHTTPStatusError(
        "exists",
        status_code=422,
        payload={"error_message": "Project with same name or path already exists"},
    )

    created = ensure_branch_repo_forked(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="bot1-branches-test-sync",
    )

    assert created is False


def test_ensure_branch_repo_forked_defers_on_gitcode_rate_limit() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)
    client.repos.fork.side_effect = GitCodeHTTPStatusError(
        "429 too many requests",
        status_code=400,
        payload={
            "error_code": 429,
            "error_message": "429 The number of times the user invokes this API is too large.",
        },
    )

    with pytest.raises(BranchRepoForkDeferred) as exc_info:
        ensure_branch_repo_forked(
            client,
            mr_owner="openJiuwen",
            mr_repo="test-sync",
            branch_owner="openjiuwen-sync",
            branch_repo="bot1-branches-test-sync",
        )

    assert exc_info.value.branch_key == "openjiuwen-sync/bot1-branches-test-sync"
    client.repos.fork.assert_called_once()


def test_ensure_branch_repo_forked_skips_fork_while_on_cooldown() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)
    client.repos.fork.side_effect = GitCodeHTTPStatusError(
        "429 too many requests",
        status_code=429,
    )

    with pytest.raises(BranchRepoForkDeferred):
        ensure_branch_repo_forked(
            client,
            mr_owner="openJiuwen",
            mr_repo="test-sync",
            branch_owner="openjiuwen-sync",
            branch_repo="bot1-branches-test-sync",
        )

    with pytest.raises(BranchRepoForkDeferred):
        ensure_branch_repo_forked(
            client,
            mr_owner="openJiuwen",
            mr_repo="test-sync",
            branch_owner="openjiuwen-sync",
            branch_repo="bot1-branches-test-sync",
        )

    assert client.repos.fork.call_count == 1


def test_ensure_branch_repo_forked_propagates_unexpected_errors() -> None:
    client = MagicMock()
    client.repos.get.side_effect = GitCodeHTTPStatusError("forbidden", status_code=403)

    with pytest.raises(GitCodeHTTPStatusError):
        ensure_branch_repo_forked(
            client,
            mr_owner="openJiuwen",
            mr_repo="test-sync",
            branch_owner="openJiuwen",
            branch_repo="bot1-branches-test-sync",
        )
