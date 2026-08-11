"""Trigger CLA Assistant recheck via the public check URL (no token)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import httpx

CLA_RECHECK_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def build_cla_recheck_url(owner: str, repo: str, pr_number: int) -> str:
    return f"https://cla-assistant.io/check/{owner}/{repo}?pullRequest={pr_number}"


def _parse_utc_iso(value: Optional[str]) -> Optional[datetime]:
    text = (value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def pending_age_seconds(
    *,
    pr: dict[str, Any],
    queued_at: str,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Age of the PR for CLA recheck gating (prefer GitHub created_at)."""
    clock = now or datetime.now(timezone.utc)
    created = _parse_utc_iso(str(pr.get("created_at") or ""))
    if created is None:
        created = _parse_utc_iso(queued_at)
    if created is None:
        return None
    return max(0.0, (clock - created).total_seconds())


def request_cla_assistant_recheck(
    owner: str,
    repo: str,
    pr_number: int,
    *,
    timeout: float = 30.0,
) -> None:
    """HTTP GET the public CLA Assistant check URL (no auth / token).

    CLA Assistant typically responds with a redirect to GitHub; that counts as
    a successful trigger. Other HTTP errors are raised to the caller.
    """
    url = build_cla_recheck_url(owner, repo, pr_number)
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        response = client.get(url)
    if response.status_code in CLA_RECHECK_REDIRECT_STATUSES:
        return
    response.raise_for_status()
