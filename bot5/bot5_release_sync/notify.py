"""Notifications for release sync (DingTalk / Feishu / webhook / email)."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional

import httpx

_LOG_PREFIX = "[bot5]"


def send_notification(body: str, *, subject: str = "[ProwX] bot5 release sync alert") -> bool:
    """Send alert via configured channels. Returns True if at least one channel succeeded."""
    ok = False

    dingtalk = os.getenv("DINGTALK_WEBHOOK", "").strip()
    if dingtalk:
        payload = {"msgtype": "text", "text": {"content": body}}
        try:
            httpx.post(dingtalk, json=payload, timeout=30.0).raise_for_status()
            ok = True
        except httpx.HTTPError:
            print(f"{_LOG_PREFIX} WARN: DingTalk webhook failed", flush=True)

    feishu = os.getenv("FEISHU_WEBHOOK", "").strip()
    if feishu:
        payload = {"msg_type": "text", "content": {"text": body}}
        try:
            httpx.post(feishu, json=payload, timeout=30.0).raise_for_status()
            ok = True
        except httpx.HTTPError:
            print(f"{_LOG_PREFIX} WARN: Feishu webhook failed", flush=True)

    webhook = os.getenv("WEBHOOK_URL", "").strip()
    if webhook:
        payload = {"text": body}
        try:
            httpx.post(webhook, json=payload, timeout=30.0).raise_for_status()
            ok = True
        except httpx.HTTPError:
            print(f"{_LOG_PREFIX} WARN: WEBHOOK_URL failed", flush=True)

    email = os.getenv("NOTIFY_EMAIL", "").strip()
    if email:
        mail_cmd = shutil.which("mail")
        if not mail_cmd:
            print(f"{_LOG_PREFIX} WARN: mail command not found, skip NOTIFY_EMAIL", flush=True)
        else:
            try:
                subprocess.run(
                    [mail_cmd, "-s", subject, email],
                    input=body,
                    text=True,
                    check=True,
                )
                ok = True
            except (OSError, subprocess.CalledProcessError):
                print(f"{_LOG_PREFIX} WARN: NOTIFY_EMAIL failed", flush=True)

    return ok


def notify_if_configured(body: str, *, subject: Optional[str] = None) -> None:
    """Send notification when any channel is configured; otherwise no-op."""
    has_channel = any(
        os.getenv(key, "").strip()
        for key in ("DINGTALK_WEBHOOK", "FEISHU_WEBHOOK", "WEBHOOK_URL", "NOTIFY_EMAIL")
    )
    if not has_channel:
        return
    send_notification(body, subject=subject or "[ProwX] bot5 release sync alert")
