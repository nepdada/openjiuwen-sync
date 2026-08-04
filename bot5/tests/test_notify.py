"""Unit tests for bot5 notification helpers."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from bot5_release_sync.notify import notify_if_configured, send_notification


def test_notify_if_configured_noop_without_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "WEBHOOK_URL", "NOTIFY_EMAIL"):
        monkeypatch.delenv(key, raising=False)
    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("should not send")

    monkeypatch.setattr("bot5_release_sync.notify.send_notification", boom)
    notify_if_configured("hello")
    assert called["n"] == 0


def test_notify_if_configured_sends_when_channel_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WEBHOOK_URL", "https://example.com/hook")
    for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "NOTIFY_EMAIL"):
        monkeypatch.delenv(key, raising=False)
    seen: list[str] = []

    def fake_send(body: str, *, subject: str = "") -> bool:
        seen.append(body)
        return True

    monkeypatch.setattr("bot5_release_sync.notify.send_notification", fake_send)
    notify_if_configured("alert-body", subject="subj")
    assert seen == ["alert-body"]


def test_send_notification_webhooks_success_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DINGTALK_WEBHOOK", "https://ding.example/hook")
    monkeypatch.setenv("FEISHU_WEBHOOK", "https://feishu.example/hook")
    monkeypatch.setenv("WEBHOOK_URL", "https://hook.example/x")
    monkeypatch.delenv("NOTIFY_EMAIL", raising=False)

    calls: list[str] = []

    def fake_post(url: str, **_kwargs):
        calls.append(url)
        response = MagicMock()
        if "feishu" in url:
            response.raise_for_status.side_effect = httpx.HTTPError("boom")
        else:
            response.raise_for_status.return_value = None
        return response

    monkeypatch.setattr("bot5_release_sync.notify.httpx.post", fake_post)
    assert send_notification("hi") is True
    assert any("ding" in u for u in calls)
    assert any("feishu" in u for u in calls)
    assert any("hook.example" in u for u in calls)


def test_send_notification_email_without_mail_cmd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "WEBHOOK_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NOTIFY_EMAIL", "a@b.c")
    monkeypatch.setattr("bot5_release_sync.notify.shutil.which", lambda _n: None)
    assert send_notification("body") is False


def test_send_notification_email_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "WEBHOOK_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NOTIFY_EMAIL", "a@b.c")
    monkeypatch.setattr("bot5_release_sync.notify.shutil.which", lambda _n: "/bin/mail")
    monkeypatch.setattr(
        "bot5_release_sync.notify.subprocess.run",
        lambda *_a, **_k: MagicMock(returncode=0),
    )
    assert send_notification("body", subject="s") is True


def test_send_notification_email_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "WEBHOOK_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NOTIFY_EMAIL", "a@b.c")
    monkeypatch.setattr("bot5_release_sync.notify.shutil.which", lambda _n: "/bin/mail")

    def boom(*_a, **_k):
        raise subprocess.CalledProcessError(1, "mail")

    monkeypatch.setattr("bot5_release_sync.notify.subprocess.run", boom)
    assert send_notification("body") is False
