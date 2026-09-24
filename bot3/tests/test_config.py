"""Bot3 configuration loading tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot3_issue_sync.config import load_config


def test_load_config_requires_github_app(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        load_config()


def test_load_config_defaults(monkeypatch, tmp_path: Path, github_app_env) -> None:
    # github_app_env fixture sets APP_ID, key file, installation id
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC", raising=False)
    cfg = load_config()
    assert cfg.state_file == tmp_path / "bot3-issue-state.json"
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 8080
    assert cfg.enable_reopen_sync is True
    assert cfg.gitcode_token == ""
    assert cfg.enable_reverse_state_sync is False
    assert cfg.enable_gitcode_to_github_sync is False
    assert cfg.github_webhook_secret == ""
    assert cfg.ignore_github_actors == frozenset()
    assert cfg.github_app_bot_login == ""
    assert "Security-Bug" in cfg.skip_issue_types
    assert "安全漏洞" in cfg.skip_issue_types
    assert cfg.log_verbose is False
    assert cfg.comment_prune_retention_days == 90
    assert cfg.comment_prune_interval_seconds == 3600.0
    assert cfg.rate_limit_retry_seconds == 3600.0
    assert cfg.rate_limit_max_wait_seconds == 3 * 24 * 3600.0


def test_load_config_skip_issue_types_env(
    monkeypatch, tmp_path: Path, github_app_env
) -> None:
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT3_SKIP_ISSUE_TYPES", "安全漏洞, Custom-Type ,")
    cfg = load_config()
    assert cfg.skip_issue_types == frozenset({"安全漏洞", "Custom-Type"})


def test_load_config_reads_reverse_sync_settings(
    monkeypatch, tmp_path: Path, github_app_env
) -> None:
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT3_ENABLE_REVERSE_STATE_SYNC", "true")
    monkeypatch.setenv("BOT3_ENABLE_GITCODE_TO_GITHUB_SYNC", "true")
    monkeypatch.setenv("BOT3_GITHUB_WEBHOOK_SECRET", "github-secret")
    monkeypatch.setenv("BOT3_IGNORE_GITHUB_ACTORS", "mirror[bot],  another-bot  ,")
    monkeypatch.setenv("BOT3_GITHUB_APP_BOT_LOGIN", "bot3-app[bot]")

    cfg = load_config()

    assert cfg.enable_reverse_state_sync is True
    assert cfg.enable_gitcode_to_github_sync is True
    assert cfg.github_webhook_secret == "github-secret"
    assert cfg.ignore_github_actors == frozenset({"mirror[bot]", "another-bot"})
    assert cfg.github_app_bot_login == "bot3-app[bot]"
