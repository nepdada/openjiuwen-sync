"""Bot 0 config: GitHub App vs PAT."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bot0_gitcode_sync.config import load_config


def _clear_github_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_PRIVATE_KEY_FILE",
        "GITHUB_APP_INSTALLATION_ID",
        "GITHUB_APP_ACCOUNT",
    ):
        monkeypatch.delenv(name, raising=False)


def _write_pem(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    path = tmp_path / "release-bot.pem"
    path.write_text(pem, encoding="utf-8")
    return path


def test_load_config_prefers_github_app_over_pat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat-should-be-ignored")
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is True
    assert config.github_app is not None
    assert config.github_app.app_id == "424242"
    assert config.github_app.installation_id == "999"
    assert config.github_token == ""


def test_load_config_falls_back_to_pat_without_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is False
    assert config.github_app is None
    assert config.github_token == "gh-pat"
    assert config.github_fork_token == "gh-pat"
    assert config.github_fork_token_configured is False


def test_load_config_app_mode_does_not_fallback_fork_to_app_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.delenv("GITHUB_FORK_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_FORK_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.uses_github_app is True
    assert config.github_fork_token == ""
    assert config.github_fork_token_configured is False


def test_load_config_keeps_explicit_fork_token_with_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem_path = _write_pem(tmp_path)
    monkeypatch.setenv("GITHUB_APP_ID", "424242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.setenv("GITHUB_FORK_TOKEN", "fork-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    config = load_config(env_dir=tmp_path)

    assert config.github_fork_token == "fork-pat"
    assert config.github_fork_token_configured is True


def test_load_config_requires_github_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")

    with pytest.raises(ValueError, match="GitHub auth required"):
        load_config(env_dir=tmp_path)


def test_github_remote_url_uses_explicit_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv(
        "GITHUB_CLONE_URL_TEMPLATE",
        "https://x-access-token:{token}@github.com/{owner}/{repo}.git",
    )

    config = load_config(env_dir=tmp_path)
    url = config.github_remote_url("acme/demo", token="fresh-install-token")
    assert url == "https://x-access-token:fresh-install-token@github.com/acme/demo.git"


def test_load_config_timeout_comment_cap_and_prune_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv("BOT0_GIT_COMMAND_TIMEOUT_SECONDS", "120")
    monkeypatch.setenv("BOT0_COMMENT_SYNC_MAX_COMMENTS", "7")
    monkeypatch.setenv("BOT0_STATE_PRUNE_RETENTION_DAYS", "14")

    config = load_config(env_dir=tmp_path)
    assert config.git_command_timeout_seconds == 120.0
    assert config.comment_sync_max_comments == 7
    assert config.state_prune_retention_days == 14


def test_load_config_webhook_max_concurrent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_github_app_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-pat")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc")
    monkeypatch.setenv("GITCODE_OWNER", "org")
    monkeypatch.setenv("GITCODE_REPO", "repo")
    monkeypatch.setenv("BOT0_WEBHOOK_MAX_CONCURRENT", "3")

    config = load_config(env_dir=tmp_path)
    assert config.webhook_max_concurrent == 3
