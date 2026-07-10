import os
from pathlib import Path
from unittest.mock import patch

from bot2_ci_writeback.config import resolve_probe_state_file


def test_resolve_probe_state_file_from_data_dir(monkeypatch) -> None:
    monkeypatch.setenv("BOT2_DATA_DIR", "/data/bot2")
    monkeypatch.delenv("BOT2_PROBE_STATE_FILE", raising=False)
    assert resolve_probe_state_file() == Path("/data/bot2/bot2-probe-state.json")


def test_resolve_probe_state_file_explicit_override(monkeypatch) -> None:
    monkeypatch.setenv("BOT2_PROBE_STATE_FILE", "/tmp/custom-probe.json")
    assert resolve_probe_state_file() == Path("/tmp/custom-probe.json")


def test_resolve_probe_state_file_local_default(monkeypatch) -> None:
    monkeypatch.delenv("BOT2_DATA_DIR", raising=False)
    monkeypatch.delenv("BOT2_PROBE_STATE_FILE", raising=False)
    assert resolve_probe_state_file() == Path("data/bot2-probe-state.json")
