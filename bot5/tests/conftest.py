"""Shared pytest fixtures for Bot5."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@pytest.fixture
def github_app_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Minimal valid GitHub App credentials in the environment."""
    pem_path = tmp_path / "github-app.pem"
    pem_path.write_text(_rsa_pem(), encoding="utf-8")
    monkeypatch.setenv("GITHUB_APP_ID", "12345")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "99")
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("GITCODE_TOKEN", "gc-test-token")
    monkeypatch.setenv("BOT_MIRROR_MAP", "gh-org/repo:gc-org/repo")
