"""Bot5 configuration loading tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot5_release_sync.config import load_config


def test_load_config_requires_github_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY_FILE", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("GITCODE_TOKEN", "tok")
    with pytest.raises(ValueError, match="GitHub App"):
        load_config()


def test_load_config_requires_mirror_map(monkeypatch: pytest.MonkeyPatch, github_app_env) -> None:
    monkeypatch.delenv("BOT_MIRROR_MAP", raising=False)
    with pytest.raises(ValueError, match="BOT_MIRROR_MAP"):
        load_config()


def test_load_config_ignores_prow_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github_app_env
) -> None:
    """Even if PROW_CONFIG points at a file, Bot5 only uses BOT_MIRROR_MAP."""
    prow = tmp_path / "prow-config.yaml"
    prow.write_text(
        "ci_mirror:\n  other-gh/other: other-gc/other\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROW_CONFIG", str(prow))
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")

    cfg = load_config()

    assert list(cfg.mirror_map.entries.keys()) == ["gh-org/repo"]
    assert "other-gh/other" not in cfg.mirror_map.entries


def test_load_config_defaults(monkeypatch: pytest.MonkeyPatch, github_app_env) -> None:
    cfg = load_config()
    assert cfg.gitcode_token == "gc-test-token"
    assert cfg.require_tag_sha_match is True
    assert cfg.sync_source_packages is False
    assert cfg.skip_tags_older_than_days == 0
    assert cfg.upload_timeout == 1800.0
    assert cfg.tmp_dir == Path("/tmp/bot5-assets")
    assert cfg.bot1_state_file is None
    assert cfg.bot3_state_file is None
    assert cfg.bot4_state_file is None
    target = cfg.mirror_map.entries["gh-org/repo"]
    assert target.gitcode_owner == "gc-org"
    assert target.gitcode_repo == "repo"


def test_load_config_ignores_missing_explicit_state_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github_app_env
) -> None:
    missing = tmp_path / "no-such-bot3-state.json"
    monkeypatch.setenv("BOT3_STATE_FILE", str(missing))
    cfg = load_config()
    assert cfg.bot3_state_file is None
