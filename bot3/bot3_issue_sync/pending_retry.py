"""Backoff helpers for durable pending webhook retries."""

from __future__ import annotations

from datetime import datetime, timezone


def deferred_retry_delay_seconds(
    attempts: int,
    *,
    base_seconds: float = 1.0,
    max_seconds: float = 60.0,
) -> float:
    """Exponential backoff from attempt count (1 → base, 2 → 2*base, …)."""
    base = max(0.05, float(base_seconds))
    cap = max(base, float(max_seconds))
    n = max(1, int(attempts))
    # Cap the exponent so 2**(n-1) cannot explode before min().
    exp = min(n - 1, 16)
    return min(cap, base * (2**exp))


def rate_limit_wait_exhausted(
    created_at: str,
    *,
    max_wait_seconds: float,
    now: datetime | None = None,
) -> bool:
    """True when a pending has waited out its whole quota-retry budget.

    Quota failures do not count toward the attempt-based abandon, so without a
    ceiling a permanently throttled token would pin the pending store until it
    rejects new webhooks. ``max_wait_seconds <= 0`` disables the ceiling; an
    unparseable ``created_at`` never abandons (we cannot prove the age).
    """
    cap = float(max_wait_seconds)
    if cap <= 0:
        return False
    raw = (created_at or "").strip()
    if not raw:
        return False
    try:
        created = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return (current - created).total_seconds() >= cap


def should_schedule_retry_wake(
    waiting_delay: float, *, drain_interval_seconds: float
) -> bool:
    """True when a Timer wake is needed instead of the periodic drain loop.

    Production drain runs every ``drain_interval_seconds``. Long waits (GitCode
    hourly quota) must not spawn a Timer per drain tick. Tests set the interval
    to 0 and still need an explicit wake.
    """
    delay = max(0.0, float(waiting_delay))
    interval = float(drain_interval_seconds)
    if interval <= 0:
        return True
    return delay <= interval
