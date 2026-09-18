"""CLI routing tests for GitHub-primary branch mirroring."""

from __future__ import annotations

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot0_gitcode_sync.__main__ import cmd_sync_branch


def test_cmd_sync_branch_routes_exact_github_sha_to_gitcode(tmp_path) -> None:
    target = SimpleNamespace(
        gitcode_owner="gitcode-org",
        gitcode_repo="demo",
        full_name="gitcode-org/demo",
    )
    mirror_map = MagicMock()
    mirror_map.resolve.return_value = target
    config = SimpleNamespace(
        mirror_map=mirror_map,
        git_workdir=tmp_path,
        force_push=True,
        push_retry_attempts=3,
        git_command_timeout_seconds=60.0,
        github_remote_url=MagicMock(return_value="https://github.com/acme/demo.git"),
        gitcode_remote_url=MagicMock(return_value="https://gitcode.com/gitcode-org/demo.git"),
    )
    syncer = MagicMock()
    syncer.sync_github_branch_to_gitcode.return_value = "a" * 40

    with patch(
        "bot0_gitcode_sync.config.load_config",
        return_value=config,
    ), patch(
        "bot0_gitcode_sync.git_sync.GitCodeToGitHubSync",
        return_value=syncer,
    ), patch(
        "bot0_gitcode_sync.github_auth.resolve_github_token",
        return_value="token",
    ), patch(
        "bot0_gitcode_sync.repo_queue.run_repo_merge",
        side_effect=lambda _key, operation: operation(),
    ), patch(
        "bot0_gitcode_sync.__main__.retry_call",
        side_effect=lambda operation, **_kwargs: operation(),
    ):
        result = cmd_sync_branch(
            Namespace(github_repo="acme/demo", branch="master")
        )

    assert result == 0
    syncer.sync_github_branch_to_gitcode.assert_called_once_with(
        "master",
        target_branch="master",
        force_push=True,
    )
    syncer.sync_branch.assert_not_called()


def test_cmd_sync_branch_supports_distinct_source_and_target(tmp_path) -> None:
    target = SimpleNamespace(
        gitcode_owner="gitcode-org",
        gitcode_repo="demo",
        full_name="gitcode-org/demo",
    )
    mirror_map = MagicMock()
    mirror_map.resolve.return_value = target
    config = SimpleNamespace(
        mirror_map=mirror_map,
        git_workdir=tmp_path,
        force_push=True,
        push_retry_attempts=3,
        git_command_timeout_seconds=60.0,
        github_remote_url=MagicMock(return_value="https://github.com/acme/demo.git"),
        gitcode_remote_url=MagicMock(return_value="https://gitcode.com/gitcode-org/demo.git"),
    )
    syncer = MagicMock()
    syncer.sync_github_branch_to_gitcode.return_value = "a" * 40

    with patch(
        "bot0_gitcode_sync.config.load_config",
        return_value=config,
    ), patch(
        "bot0_gitcode_sync.git_sync.GitCodeToGitHubSync",
        return_value=syncer,
    ), patch(
        "bot0_gitcode_sync.github_auth.resolve_github_token",
        return_value="token",
    ), patch(
        "bot0_gitcode_sync.repo_queue.run_repo_merge",
        side_effect=lambda _key, operation: operation(),
    ), patch(
        "bot0_gitcode_sync.__main__.retry_call",
        side_effect=lambda operation, **_kwargs: operation(),
    ):
        result = cmd_sync_branch(
            Namespace(
                github_repo="acme/demo",
                branch="master",
                source_branch="main",
                target_branch="master",
            )
        )

    assert result == 0
    syncer.sync_github_branch_to_gitcode.assert_called_once_with(
        "main",
        target_branch="master",
        force_push=True,
    )
