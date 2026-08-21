"""Retry policy for transient GitCode API failures."""

from __future__ import annotations

from typing import Any

import httpx

from ._exceptions import GitCodeHTTPStatusError

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 1.0
DEFAULT_MAX_DELAY = 30.0

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_QUOTA_MESSAGE = "the number of times the user invokes this api is too large"


def _payload_reports_quota(payload: Any) -> bool:
    """Return True when a response body carries GitCode's quota signature."""
    if isinstance(payload, dict):
        error_code = payload.get("error_code")
        if error_code == 429 or str(error_code) == "429":
            return True
        text = str(payload.get("error_message") or payload.get("message") or "")
    else:
        text = str(payload or "")
    lowered = text.lower()
    if _QUOTA_MESSAGE in lowered:
        return True
    return "429" in lowered and ("too large" in lowered or "too many" in lowered)


def is_quota_exhausted(status_code: int, payload: Any = None) -> bool:
    """Return True for GitCode's per-user hourly quota rejection.

    GitCode reports quota exhaustion either as HTTP 429 or as a 5xx whose body
    still carries ``error_code: 429``. Retrying inside the same quota window
    cannot succeed, so callers must surface the failure instead of hammering.
    """
    if status_code == 429:
        return True
    if status_code >= 500:
        return _payload_reports_quota(payload)
    return False


def response_reports_quota(response: httpx.Response) -> bool:
    """Return True when ``response`` is a quota rejection, parsing the body if needed."""
    if response.status_code == 429:
        return True
    if response.status_code < 500:
        return False
    try:
        payload: Any = response.json()
    except ValueError:
        payload = response.text
    except httpx.StreamError:
        # Streamed body was never read; nothing to inspect.
        return False
    return _payload_reports_quota(payload)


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
        if is_quota_exhausted(exc.status_code, getattr(exc, "payload", None)):
            return False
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
