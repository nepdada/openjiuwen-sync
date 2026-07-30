"""GitHub release client upload tests."""

from __future__ import annotations

from pathlib import Path

import httpx

from bot5_release_sync.github_client import GitHubReleaseClient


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
