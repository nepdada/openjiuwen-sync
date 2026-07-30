"""Download GitCode release assets with attachment vs archive URL routing.

Upstream ``GitCode-API`` only exposes ``releases.download_attachment``. Vendored
pair-sync used ``download_asset`` that also fetches ``/-/archive/...`` via the
browser download URL. This module preserves that behavior without changing
GitCode-API.
"""

from __future__ import annotations

from typing import Optional

import httpx
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeHTTPStatusError


def _is_gc_release_attachment_url(url: str) -> bool:
    return "/-/releases/" in url and "/downloads/" in url


def _is_gc_archive_download_url(url: str) -> bool:
    return "/-/archive/" in url


def _download_url(client: GitCode, url: str, *, timeout: Optional[float]) -> bytes:
    headers = {
        "Accept": "*/*",
        "Authorization": f"Bearer {client.decrypt(client.api_key)}",
    }
    response = client._client.get(
        url,
        headers=headers,
        timeout=timeout or client.timeout,
        follow_redirects=True,
    )
    if response.status_code >= 400:
        raise GitCodeHTTPStatusError(
            f"GitCode download failed: HTTP {response.status_code}",
            status_code=response.status_code,
            payload=None,
        )
    return response.content


def download_asset(
    client: GitCode,
    *,
    tag: str,
    file_name: str,
    browser_download_url: Optional[str] = None,
    owner: Optional[str] = None,
    repo: Optional[str] = None,
    download_timeout: Optional[float] = None,
) -> bytes:
    """Download a release asset (attachment API or archive browser URL)."""
    if browser_download_url and _is_gc_release_attachment_url(browser_download_url):
        return client.releases.download_attachment(
            tag=tag,
            file_name=file_name,
            owner=owner,
            repo=repo,
        )

    if browser_download_url and _is_gc_archive_download_url(browser_download_url):
        return _download_url(client, browser_download_url, timeout=download_timeout)

    if browser_download_url:
        try:
            return _download_url(client, browser_download_url, timeout=download_timeout)
        except (GitCodeHTTPStatusError, httpx.HTTPError) as exc:
            status = getattr(exc, "status_code", None)
            if status != 403:
                raise

    return client.releases.download_attachment(
        tag=tag,
        file_name=file_name,
        owner=owner,
        repo=repo,
    )
