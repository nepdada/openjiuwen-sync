"""Tests for bot0 webhook path matching (shared-host prefixes)."""

from __future__ import annotations

from bot0_gitcode_sync.server import is_gitcode_webhook_path, is_health_path


def test_health_paths() -> None:
    assert is_health_path("/health")
    assert is_health_path("/healthz")
    assert is_health_path("/bot0/health")
    assert is_health_path("/bot0-studio/healthz?x=1")
    assert not is_health_path("/bot0/gitcode/webhook")


def test_gitcode_webhook_paths() -> None:
    assert is_gitcode_webhook_path("/webhook")
    assert is_gitcode_webhook_path("/gitcode/webhook")
    assert is_gitcode_webhook_path("/gitcode-studio/webhook")
    assert is_gitcode_webhook_path("/bot0/gitcode/webhook")
    assert is_gitcode_webhook_path("/bot0-studio/gitcode/webhook")
    assert is_gitcode_webhook_path("/bot0/gitcode/webhook?delivery=1")
    assert not is_gitcode_webhook_path("/bot0/health")
    assert not is_gitcode_webhook_path("/github/webhook")
