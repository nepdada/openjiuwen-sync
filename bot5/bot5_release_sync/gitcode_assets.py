"""Download GitCode release assets to a temp file (streamed, not fully buffered).

Upstream ``GitCode-API`` ``download_attachment`` returns ``bytes``. For multi-GB
release assets we stream into a file so peak RSS stays a small chunk buffer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import httpx
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeHTTPStatusError

# 1 MiB chunks — keeps memory flat while writing multi-GB assets.
_STREAM_CHUNK_SIZE = 1024 * 1024


def _is_gc_release_attachment_url(url: str) -> bool:
    return "/-/releases/" in url and "/downloads/" in url


def _is_gc_archive_download_url(url: str) -> bool:
    return "/-/archive/" in url


def _stream_response_to_file(response: httpx.Response, dest: Path) -> int:
    """Write a streaming HTTP response body to ``dest``. Returns bytes written."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with dest.open("wb") as out:
        for chunk in response.iter_bytes(chunk_size=_STREAM_CHUNK_SIZE):
            if not chunk:
                continue
            out.write(chunk)
            written += len(chunk)
    return written


def _stream_get_to_file(
    client: GitCode,
    url: str,
    dest: Path,
    *,
    timeout: Optional[float],
    headers: Optional[dict[str, str]] = None,
) -> int:
    req_headers = {
        "Accept": "*/*",
        "Authorization": f"Bearer {client.decrypt(client.api_key)}",
    }
    if headers:
        req_headers.update(headers)
    with client._client.stream(
        "GET",
        url,
        headers=req_headers,
        timeout=timeout or client.timeout,
        follow_redirects=True,
    ) as response:
        if response.status_code >= 400:
            # Drain body so the connection can be reused / closed cleanly, and keep
            # it as the payload so quota rejections stay recognizable upstream.
            payload: Any = None
            try:
                response.read()
                try:
                    payload = response.json()
                except ValueError:
                    payload = response.text
            except httpx.HTTPError:
                payload = None
            raise GitCodeHTTPStatusError(
                f"GitCode download failed: HTTP {response.status_code}",
                status_code=response.status_code,
                payload=payload,
            )
        return _stream_response_to_file(response, dest)


def _download_attachment_to_file(
    client: GitCode,
    *,
    tag: str,
    file_name: str,
    dest: Path,
    owner: Optional[str] = None,
    repo: Optional[str] = None,
    download_timeout: Optional[float] = None,
) -> int:
    path = client._repo_path(
        "releases",
        tag,
        "attach_files",
        file_name,
        "download",
        owner=owner,
        repo=repo,
    )
    url = client._full_url(path)
    return _stream_get_to_file(client, url, dest, timeout=download_timeout)


def download_asset_to_file(
    client: GitCode,
    dest: Path,
    *,
    tag: str,
    file_name: str,
    browser_download_url: Optional[str] = None,
    owner: Optional[str] = None,
    repo: Optional[str] = None,
    download_timeout: Optional[float] = None,
) -> int:
    """Stream a release asset to ``dest``. Returns bytes written.

    Routing matches the former in-memory ``download_asset`` helper:
    attachment web URLs use the attach_files API; archive URLs use the
    browser download URL.
    """
    if browser_download_url and _is_gc_release_attachment_url(browser_download_url):
        return _download_attachment_to_file(
            client,
            tag=tag,
            file_name=file_name,
            dest=dest,
            owner=owner,
            repo=repo,
            download_timeout=download_timeout,
        )

    if browser_download_url and _is_gc_archive_download_url(browser_download_url):
        return _stream_get_to_file(
            client, browser_download_url, dest, timeout=download_timeout
        )

    if browser_download_url:
        try:
            return _stream_get_to_file(
                client, browser_download_url, dest, timeout=download_timeout
            )
        except (GitCodeHTTPStatusError, httpx.HTTPError) as exc:
            status = getattr(exc, "status_code", None)
            if status != 403:
                raise

    return _download_attachment_to_file(
        client,
        tag=tag,
        file_name=file_name,
        dest=dest,
        owner=owner,
        repo=repo,
        download_timeout=download_timeout,
    )
