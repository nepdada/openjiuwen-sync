import httpx
import pytest

from gitcode_api._exceptions import GitCodeHTTPStatusError
from gitcode_api._retry import is_retryable_http_status, retry_delay_seconds


def test_is_retryable_http_status() -> None:
    assert is_retryable_http_status(429) is True
    assert is_retryable_http_status(503) is True
    assert is_retryable_http_status(404) is False
    assert is_retryable_http_status(422) is False
    assert is_retryable_http_status(403) is False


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
