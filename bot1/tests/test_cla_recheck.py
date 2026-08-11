"""Tests for CLA Assistant recheck trigger."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx

from bot1_pr_mirror.cla_recheck import (
    build_cla_recheck_url,
    pending_age_seconds,
    request_cla_assistant_recheck,
)


def test_build_cla_recheck_url() -> None:
    assert (
        build_cla_recheck_url("openJiuwen-ai", "jiuwenswarm", 2741)
        == "https://cla-assistant.io/check/openJiuwen-ai/jiuwenswarm?pullRequest=2741"
    )


def test_request_cla_assistant_recheck_gets_public_url_without_auth() -> None:
    response = MagicMock()
    response.status_code = 302
    response.raise_for_status.return_value = None

    with patch("bot1_pr_mirror.cla_recheck.httpx.Client") as mock_client_cls:
        client = mock_client_cls.return_value.__enter__.return_value
        client.get.return_value = response
        request_cla_assistant_recheck("acme", "demo", 123, timeout=5.0)

    mock_client_cls.assert_called_once()
    kwargs = mock_client_cls.call_args.kwargs
    assert kwargs["timeout"] == 5.0
    assert kwargs["follow_redirects"] is False
    client.get.assert_called_once_with(
        "https://cla-assistant.io/check/acme/demo?pullRequest=123"
    )
    # No Authorization header on the client (public trigger).
    headers = kwargs.get("headers") or {}
    assert "Authorization" not in headers


def test_request_cla_assistant_recheck_accepts_redirect() -> None:
    response = MagicMock()
    response.status_code = 302
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "redirect",
        request=MagicMock(),
        response=response,
    )

    with patch("bot1_pr_mirror.cla_recheck.httpx.Client") as mock_client_cls:
        client = mock_client_cls.return_value.__enter__.return_value
        client.get.return_value = response
        # Should not raise — redirect means CLA Assistant accepted the trigger.
        request_cla_assistant_recheck("acme", "demo", 1)


def test_pending_age_seconds_prefers_pr_created_at() -> None:
    created = datetime.now(timezone.utc) - timedelta(minutes=30)
    age = pending_age_seconds(
        pr={"created_at": created.isoformat().replace("+00:00", "Z")},
        queued_at="2026-01-01T00:00:00+00:00",
        now=datetime.now(timezone.utc),
    )
    assert age is not None
    assert 29 * 60 <= age <= 31 * 60


def test_pending_age_seconds_falls_back_to_queued_at() -> None:
    now = datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc)
    age = pending_age_seconds(
        pr={},
        queued_at="2026-01-01T00:00:00+00:00",
        now=now,
    )
    assert age == 20 * 60
