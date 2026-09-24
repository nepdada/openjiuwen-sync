"""Config flags for bidirectional comment sync."""

from __future__ import annotations

import os

import pytest

from bot2_ci_writeback.config import load_config


def _base_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc-token")
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync",
    )
    monkeypatch.setenv("BOT2_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("BOT2_ENABLE_GITHUB_COMMENT_SYNC", raising=False)
    monkeypatch.delenv("BOT2_RECONCILE_INTERVAL_SECONDS", raising=False)
    monkeypatch.delenv("BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC", raising=False)
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("BOT2_GITHUB_BOT_LOGINS", raising=False)


def test_github_comment_sync_defaults_off(monkeypatch, tmp_path) -> None:
    _base_env(monkeypatch, tmp_path)
    cfg = load_config(env_dir=tmp_path)
    assert cfg.enable_github_comment_sync is False
    assert cfg.enable_gitcode_to_github_sync is False
    assert cfg.reconcile_interval_seconds == 900.0
    assert cfg.github_webhook_secret == ""
    assert cfg.github_bot_logins == frozenset()


def test_github_comment_sync_flags_from_env(monkeypatch, tmp_path) -> None:
    _base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BOT2_ENABLE_GITHUB_COMMENT_SYNC", "true")
    monkeypatch.setenv("BOT2_RECONCILE_INTERVAL_SECONDS", "120")
    monkeypatch.setenv("BOT2_ENABLE_GITCODE_TO_GITHUB_SYNC", "true")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "whsec")
    monkeypatch.setenv("BOT2_GITHUB_BOT_LOGINS", "dependabot[bot], my-bot")
    cfg = load_config(env_dir=tmp_path)
    assert cfg.enable_github_comment_sync is True
    assert cfg.enable_gitcode_to_github_sync is True
    assert cfg.reconcile_interval_seconds == 120.0
    assert cfg.github_webhook_secret == "whsec"
    assert cfg.github_bot_logins == frozenset({"dependabot[bot]", "my-bot"})
