"""Config loading: GitHub App vs PAT."""

from __future__ import annotations

from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from bot2_ci_writeback.config import load_config


def _pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def test_load_config_prefers_github_app(tmp_path: Path, monkeypatch) -> None:
    pem_path = tmp_path / "app.pem"
    pem_path.write_text(_pem(), encoding="utf-8")
    monkeypatch.setenv("BOT_MIRROR_MAP", "openJiuwen-ai/test-sync:openJiuwen/test-sync")
    monkeypatch.setenv("GITCODE_ACCESS_TOKEN", "gc-token")
    monkeypatch.setenv("GITHUB_APP_ID", "4242")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "999")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)

    cfg = load_config(env_dir=tmp_path)
    assert cfg.uses_github_app is True
    assert cfg.github_app is not None
    assert cfg.github_app.app_id == "4242"
    assert cfg.github_app.installation_id == "999"
    assert cfg.github_token == ""
