"""Tests for streamed GitCode asset download to disk."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot5_release_sync.gitcode_assets import download_asset_to_file
from bot5_release_sync.sync_releases import _is_gitcode_quota_error


def test_download_asset_to_file_streams_attachment(tmp_path: Path) -> None:
    payload = b"x" * 3000

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/attach_files/" in str(request.url)
        assert request.url.path.endswith("/download")
        return httpx.Response(200, content=payload)

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gitcode.com/api/v5")
    dest = tmp_path / "asset.bin"
    with GitCode(api_key="tok", owner="gc", repo="r", http_client=http) as client:
        written = download_asset_to_file(
            client,
            dest,
            tag="v1.0.0",
            file_name="big.bin",
            browser_download_url="https://gitcode.com/gc/r/-/releases/v1.0.0/downloads/big.bin",
        )
    assert written == len(payload)
    assert dest.read_bytes() == payload


def test_download_asset_to_file_uses_archive_url(tmp_path: Path) -> None:
    payload = b"archive-bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/-/archive/" in str(request.url)
        return httpx.Response(200, content=payload)

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gitcode.com/api/v5")
    dest = tmp_path / "src.zip"
    with GitCode(api_key="tok", owner="gc", repo="r", http_client=http) as client:
        written = download_asset_to_file(
            client,
            dest,
            tag="v1.0.0",
            file_name="v1.0.0.zip",
            browser_download_url="https://gitcode.com/gc/r/-/archive/v1.0.0.zip",
        )
    assert written == len(payload)
    assert dest.read_bytes() == payload


def test_download_asset_to_file_keeps_quota_payload(tmp_path: Path) -> None:
    quota = {
        "error_code": 429,
        "error_message": "the number of times the user invokes this api is too large",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json=quota)

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gitcode.com/api/v5")
    dest = tmp_path / "quota.bin"
    with GitCode(api_key="tok", owner="gc", repo="r", http_client=http) as client:
        with pytest.raises(GitCodeHTTPStatusError) as exc_info:
            download_asset_to_file(
                client,
                dest,
                tag="v1.0.0",
                file_name="big.bin",
                browser_download_url="https://gitcode.com/gc/r/-/archive/v1.0.0.zip",
            )
    assert _is_gitcode_quota_error(exc_info.value) is True


def test_download_asset_to_file_keeps_text_quota_body(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            text="<html>error_code 429: the number of times the user invokes this API is too large</html>",
        )

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gitcode.com/api/v5")
    dest = tmp_path / "quota.bin"
    with GitCode(api_key="tok", owner="gc", repo="r", http_client=http) as client:
        with pytest.raises(GitCodeHTTPStatusError) as exc_info:
            download_asset_to_file(
                client,
                dest,
                tag="v1.0.0",
                file_name="big.bin",
                browser_download_url="https://gitcode.com/gc/r/-/archive/v1.0.0.zip",
            )
    assert _is_gitcode_quota_error(exc_info.value) is True


def test_download_asset_to_file_http_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    transport = httpx.MockTransport(handler)
    http = httpx.Client(transport=transport, base_url="https://gitcode.com/api/v5")
    dest = tmp_path / "fail.bin"
    with GitCode(api_key="tok", owner="gc", repo="r", http_client=http) as client:
        with pytest.raises(Exception):
            download_asset_to_file(
                client,
                dest,
                tag="v1.0.0",
                file_name="x.bin",
                browser_download_url=None,
            )
