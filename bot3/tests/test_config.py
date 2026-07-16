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
    cfg = load_config()
    assert cfg.state_file == tmp_path / "bot3-issue-state.json"
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 8080
    assert cfg.enable_reopen_sync is True
    assert cfg.gitcode_token == ""
