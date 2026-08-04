"""Bot 0 GitHub token resolution (App vs PAT)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot0_gitcode_sync import github_auth
from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.github_auth import _app_auth_for, resolve_github_token
from shared.config import MirrorMap, MirrorTarget
from shared.github_app import GitHubAppCredentials


def _base_config(tmp_path: Path, **overrides: object) -> Bot0Config:
    mirror = MirrorMap(
        entries={
            "acme/demo": MirrorTarget(gitcode_owner="gc", gitcode_repo="demo"),
        }
    )
    defaults = dict(
        github_token="gh-pat",
        github_fork_token="gh-pat",
        gitcode_token="gc",
        mirror_map=mirror,
        github_clone_url_template="https://x-access-token:{token}@github.com/{owner}/{repo}.git",
        gitcode_clone_url_template="https://oauth2:{token}@gitcode.com/{owner}/{repo}.git",
        state_file=tmp_path / "state.json",
        git_workdir=tmp_path / "git",
        force_push=True,
        push_retry_attempts=3,
        api_retry_attempts=3,
        listen_host="127.0.0.1",
        listen_port=8082,
        webhook_secret="",
        skip_git_sync=True,
        default_github_repo="",
        merged_label="merged",
        merge_github_pr=False,
        github_pr_merge_method="merge",
        poll_interval_seconds=60,
        poll_merged_limit=50,
        poll_merged_max_age_seconds=86400,
        export_gitcode_native_pr=False,
        native_pr_branch_prefix="gitcode-mr-",
        native_pr_merge_method="merge",
        export_native_pr_non_fatal=True,
        native_pr_mirror_label="check-successful",
        delete_exported_branch_after_merge=True,
        comment_sync_enabled=False,
        comment_sync_worker_enabled=True,
        comment_sync_interval_seconds=60,
        comment_sync_batch_size=20,
        comment_sync_max_attempts=20,
        comment_sync_max_comments=10,
        comment_sync_include_bot_comments=True,
        comment_sync_skip_system_messages=True,
        comment_sync_transport_filters=True,
        comment_sync_marker="<!-- bot0-gitcode-comment-sync -->",
        comment_sync_mode="denylist",
        git_command_timeout_seconds=600.0,
        state_prune_retention_days=30,
        webhook_max_concurrent=10,
    )
    defaults.update(overrides)
    return Bot0Config(**defaults)


def test_resolve_github_token_returns_pat(tmp_path: Path) -> None:
    config = _base_config(tmp_path)
    assert resolve_github_token(config) == "gh-pat"


def test_resolve_github_token_uses_app_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    creds = GitHubAppCredentials(
        app_id="1",
        private_key_pem="-----BEGIN PRIVATE KEY-----\nX\n-----END PRIVATE KEY-----\n",
        installation_id="2",
    )
    config = _base_config(tmp_path, github_token="", github_app=creds)

    fake_auth = MagicMock()
    fake_auth.get_token.return_value = "ghs_install"
    monkeypatch.setattr(
        "bot0_gitcode_sync.github_auth._app_auth_for",
        lambda _cfg: fake_auth,
    )

    assert resolve_github_token(config) == "ghs_install"
    fake_auth.get_token.assert_called_once()


def test_app_auth_for_caches_and_replaces_on_credential_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github_auth._APP_AUTH = None
    github_auth._APP_AUTH_KEY = ""

    created: list[object] = []

    class FakeAppAuth:
        def __init__(self, creds: GitHubAppCredentials) -> None:
            self.creds = creds
            created.append(creds)
            self.closed = False

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("bot0_gitcode_sync.github_auth.GitHubAppAuth", FakeAppAuth)

    creds_a = GitHubAppCredentials(
        app_id="1",
        private_key_pem="key-a",
        installation_id="10",
        account_login="acct",
    )
    config_a = _base_config(tmp_path, github_token="", github_app=creds_a)
    first = _app_auth_for(config_a)
    second = _app_auth_for(config_a)
    assert first is second
    assert len(created) == 1

    creds_b = GitHubAppCredentials(
        app_id="1",
        private_key_pem="key-b",
        installation_id="10",
        account_login="acct",
    )
    config_b = _base_config(tmp_path, github_token="", github_app=creds_b)
    third = _app_auth_for(config_b)
    assert third is not first
    assert first.closed is True  # type: ignore[union-attr]
    assert len(created) == 2

    github_auth._APP_AUTH = None
    github_auth._APP_AUTH_KEY = ""
