"""GitHub release client upload tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from bot5_release_sync.github_client import GitHubReleaseClient


@dataclass
class RecordingTokenProvider:
    tokens: list[str]
    valid_for_calls: list[float] = field(default_factory=list)
    invalidate_count: int = 0
    _index: int = 0

    def get_token(self, *, valid_for: float = 0) -> str:
        self.valid_for_calls.append(valid_for)
        return self.tokens[self._index]

    def invalidate(self) -> None:
        self.invalidate_count += 1
        self._index = min(self._index + 1, len(self.tokens) - 1)


def test_upload_asset_from_path_sets_content_length(tmp_path: Path) -> None:
    payload = b"hello-release-asset"
    asset_path = tmp_path / "pkg.whl"
    asset_path.write_bytes(payload)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["content_length"] = request.headers.get("content-length")
        seen["body"] = request.content
        return httpx.Response(201, json={"id": 1})

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://api.github.com")
    with GitHubReleaseClient("tok", http_client=http) as client:
        client.upload_asset(
            "",
            file_name="pkg.whl",
            content=asset_path,
            upload_timeout=30.0,
            owner="gh",
            repo="r",
            release_id=99,
        )

    assert "releases/99/assets" in str(seen["url"])
    assert seen["content_length"] == str(len(payload))
    assert seen["body"] == payload


def test_upload_asset_asks_for_token_covering_upload_timeout(tmp_path: Path) -> None:
    asset_path = tmp_path / "pkg.bin"
    asset_path.write_bytes(b"x")
    provider = RecordingTokenProvider(tokens=["ghs_a"])

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"id": 1})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    with GitHubReleaseClient(provider, http_client=http) as client:
        client.upload_asset(
            "",
            file_name="pkg.bin",
            content=asset_path,
            upload_timeout=1800.0,
            owner="gh",
            repo="r",
            release_id=99,
        )

    assert 1800.0 in provider.valid_for_calls
    assert provider.invalidate_count == 0


def test_upload_asset_retries_401_once_after_invalidate(tmp_path: Path) -> None:
    asset_path = tmp_path / "pkg.bin"
    asset_path.write_bytes(b"x")
    provider = RecordingTokenProvider(tokens=["ghs_old", "ghs_new"])
    auths: list[str] = []
    posts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            return httpx.Response(404)
        posts["n"] += 1
        auths.append(request.headers.get("authorization") or "")
        if posts["n"] == 1:
            return httpx.Response(401, json={"message": "Bad credentials"})
        return httpx.Response(201, json={"id": 1})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    with GitHubReleaseClient(provider, http_client=http) as client:
        client.upload_asset(
            "",
            file_name="pkg.bin",
            content=asset_path,
            upload_timeout=1800.0,
            owner="gh",
            repo="r",
            release_id=99,
        )

    assert posts["n"] == 2
    assert provider.invalidate_count == 1
    assert auths == ["Bearer ghs_old", "Bearer ghs_new"]


def test_upload_asset_does_not_retry_permanent_401(tmp_path: Path) -> None:
    asset_path = tmp_path / "pkg.bin"
    asset_path.write_bytes(b"x")
    provider = RecordingTokenProvider(tokens=["ghs_a", "ghs_b", "ghs_c"])
    posts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            return httpx.Response(404)
        posts["n"] += 1
        return httpx.Response(401, json={"message": "Bad credentials"})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.github.com")
    with GitHubReleaseClient(provider, http_client=http) as client:
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            client.upload_asset(
                "",
                file_name="pkg.bin",
                content=asset_path,
                upload_timeout=1800.0,
                owner="gh",
                repo="r",
                release_id=99,
            )

    assert exc_info.value.response.status_code == 401
    assert posts["n"] == 2
    assert provider.invalidate_count == 1
