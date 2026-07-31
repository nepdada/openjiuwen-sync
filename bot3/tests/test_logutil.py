"""Bot3 quiet-by-default logging."""

from __future__ import annotations

from pathlib import Path

from bot3_issue_sync import logutil
from bot3_issue_sync.config import load_config


def test_log_verbose_gated_by_default(capsys) -> None:
    logutil.configure_log_verbose(verbose=False)
    logutil.log("bot3", "always visible")
    logutil.log("bot3", "noise only", verbose=True)
    out = capsys.readouterr().out
    assert "always visible" in out
    assert "noise only" not in out


def test_log_verbose_when_enabled(capsys) -> None:
    logutil.configure_log_verbose(verbose=True)
    logutil.log("bot3", "noise only", verbose=True)
    assert "noise only" in capsys.readouterr().out
    logutil.configure_log_verbose(verbose=False)


def test_load_config_wires_log_verbose(
    monkeypatch, tmp_path: Path, github_app_env
) -> None:
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
    monkeypatch.setenv("BOT3_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOT3_LOG_VERBOSE", "true")
    cfg = load_config()
    assert cfg.log_verbose is True
    assert logutil.log_verbose_enabled() is True
    logutil.configure_log_verbose(verbose=False)
