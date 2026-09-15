"""Retry utilities with exponential backoff."""

from __future__ import annotations

import time
from typing import Callable, TypeVar

from shared.retry.transient import is_transient_github_error, is_transient_git_sync_error

T = TypeVar("T")

PUSH_RETRY_DELAYS = (5.0, 10.0, 20.0)


def retry_call(
    fn: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    should_retry: Callable[[BaseException], bool] | None = None,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """Call ``fn`` up to ``max_attempts`` times with exponential backoff.

    ``on_retry(attempt, exc)`` fires before each backoff sleep so callers can
    log transient failures.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except BaseException as exc:
            if should_retry is not None:
                if not should_retry(exc):
                    raise
            elif not isinstance(exc, retry_on):
                raise
            last_exc = exc
            if attempt >= max_attempts:
                break
            if on_retry is not None:
                try:
                    on_retry(attempt, exc)
                except Exception:  # noqa: BLE001 - logging must never break retry
                    pass
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            time.sleep(delay)

    assert last_exc is not None
    raise last_exc


__all__ = [
    "PUSH_RETRY_DELAYS",
    "is_transient_github_error",
    "is_transient_git_sync_error",
    "retry_call",
]
