"""Webhook secret verification."""

from __future__ import annotations

from bot4_pr_sync.webhook import verify_gitcode_webhook_secret


def test_empty_secret_always_passes() -> None:
    assert verify_gitcode_webhook_secret(header_token="", secret="") is True
    assert verify_gitcode_webhook_secret(header_token="anything", secret="") is True


def test_matching_secret() -> None:
    assert verify_gitcode_webhook_secret(header_token="tok", secret="tok") is True
    assert verify_gitcode_webhook_secret(header_token=" tok ", secret="tok") is True


def test_mismatch_or_missing_header() -> None:
    assert verify_gitcode_webhook_secret(header_token="", secret="tok") is False
    assert verify_gitcode_webhook_secret(header_token="other", secret="tok") is False
