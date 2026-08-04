"""github_app_auth re-exports shared helpers."""

from __future__ import annotations

from bot4_pr_sync import github_app_auth


def test_exports() -> None:
    assert github_app_auth.GitHubAppAuth is not None
    assert github_app_auth.GitHubAppCredentials is not None
    assert callable(github_app_auth.load_github_app_credentials_from_env)
