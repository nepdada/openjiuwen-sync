"""Backoff helpers for durable pending webhook retries."""

from __future__ import annotations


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
