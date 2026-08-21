import httpx
import pytest

from gitcode_api._exceptions import GitCodeHTTPStatusError
from gitcode_api._retry import (
    is_quota_exhausted,
    is_retryable_gitcode_error,
    is_retryable_http_status,
    retry_delay_seconds,
)

QUOTA_BODY = {
    "error_code": 429,
    "error_message": "the number of times the user invokes this api is too large",
}


def test_is_retryable_http_status() -> None:
    assert is_retryable_http_status(429) is True
    assert is_retryable_http_status(503) is True
    assert is_retryable_http_status(404) is False
    assert is_retryable_http_status(422) is False
    assert is_retryable_http_status(403) is False


def test_is_quota_exhausted_detects_wrapped_429() -> None:
    assert is_quota_exhausted(429) is True
    assert is_quota_exhausted(500, QUOTA_BODY) is True
    assert is_quota_exhausted(500, {"error_code": "429"}) is True
    assert is_quota_exhausted(503, QUOTA_BODY["error_message"]) is True
    assert is_quota_exhausted(500, {"message": "internal server error"}) is False
    assert is_quota_exhausted(500) is False
    assert is_quota_exhausted(403, QUOTA_BODY) is False


def test_is_retryable_gitcode_error_skips_quota() -> None:
    quota = GitCodeHTTPStatusError("quota", status_code=500, payload=QUOTA_BODY)
    transient = GitCodeHTTPStatusError("boom", status_code=500, payload={"message": "boom"})
    assert is_retryable_gitcode_error(quota) is False
    assert is_retryable_gitcode_error(transient) is True
    assert is_retryable_gitcode_error(GitCodeHTTPStatusError("quota", status_code=429, payload=None)) is False


def test_retry_delay_honors_retry_after() -> None:
    assert retry_delay_seconds(attempt=1, status_code=429, retry_after="12") == 12.0


def test_request_retries_transient_503(sync_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(503, json={"message": "temporary"})
        return httpx.Response(200, json={"login": "bot"})

    client, http_client = sync_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        result = client.users.me()
        assert result.login == "bot"
        assert calls["count"] == 2
    finally:
        client.close()
        http_client.close()


def test_request_does_not_retry_404(sync_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(404, json={"message": "404 Not Found"})

    client, http_client = sync_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        with pytest.raises(GitCodeHTTPStatusError) as exc_info:
            client.repos.get()
        assert exc_info.value.status_code == 404
        assert calls["count"] == 1
    finally:
        client.close()
        http_client.close()


def test_request_does_not_retry_wrapped_quota_500(sync_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(500, json=QUOTA_BODY)

    client, http_client = sync_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        with pytest.raises(GitCodeHTTPStatusError) as exc_info:
            client.repos.get()
        assert exc_info.value.status_code == 500
        # Bot 1 / Bot 4 read error_code off the payload to trigger their own backoff.
        assert exc_info.value.payload == QUOTA_BODY
        assert calls["count"] == 1
    finally:
        client.close()
        http_client.close()


def test_request_does_not_retry_429(sync_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(429, json=QUOTA_BODY, headers={"Retry-After": "3600"})

    client, http_client = sync_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        with pytest.raises(GitCodeHTTPStatusError) as exc_info:
            client.repos.get()
        assert exc_info.value.status_code == 429
        assert calls["count"] == 1
    finally:
        client.close()
        http_client.close()


@pytest.mark.asyncio
async def test_async_request_does_not_retry_wrapped_quota_500(async_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(500, json=QUOTA_BODY)

    client, http_client = async_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        with pytest.raises(GitCodeHTTPStatusError):
            await client.repos.get()
        assert calls["count"] == 1
    finally:
        await client.close()
        await http_client.aclose()


def test_request_does_not_retry_422(sync_client_factory) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(422, json={"message": "bad payload"})

    client, http_client = sync_client_factory(handler, owner="SushiNinja", repo="GitCode-API")
    try:
        with pytest.raises(GitCodeHTTPStatusError):
            client.repos.get()
        assert calls["count"] == 1
    finally:
        client.close()
        http_client.close()
