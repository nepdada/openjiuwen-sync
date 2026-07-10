"""Retry policy for transient GitCode API failures."""

from __future__ import annotations

import httpx

from ._exceptions import GitCodeHTTPStatusError

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 1.0
DEFAULT_MAX_DELAY = 30.0

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def is_retryable_http_status(status_code: int) -> bool:
    """Return True for transient HTTP statuses worth retrying."""
    if status_code in _RETRYABLE_STATUS:
        return True
    if 400 <= status_code < 500:
        return False
    return status_code >= 500


def is_retryable_transport_error(exc: BaseException) -> bool:
    """Return True for network-level errors before an HTTP response is parsed."""
    return isinstance(exc, (httpx.TimeoutException, httpx.NetworkError))


def is_retryable_gitcode_error(exc: BaseException) -> bool:
    """Return True when a raised GitCode SDK error should be retried."""
    if isinstance(exc, GitCodeHTTPStatusError):
        return is_retryable_http_status(exc.status_code)
    return is_retryable_transport_error(exc)


def retry_delay_seconds(
    *,
    attempt: int,
    status_code: int | None = None,
    retry_after: str | None = None,
    base_delay: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
) -> float:
    """Compute sleep duration before the next attempt (``attempt`` is 1-based)."""
    if status_code == 429 and retry_after:
        try:
            parsed = float(retry_after.strip())
            if parsed >= 0:
                return min(parsed, max_delay)
        except ValueError:
            pass
    return min(base_delay * (2 ** (attempt - 1)), max_delay)


def parse_retry_after(response: httpx.Response) -> str | None:
    return response.headers.get("Retry-After")
