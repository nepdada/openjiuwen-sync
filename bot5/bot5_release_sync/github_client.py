"""Minimal GitHub Releases REST client."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Union

import httpx


class TokenProvider(Protocol):
    def get_token(self, *, valid_for: float = 0.0) -> str:
        """Return a valid Bearer token (may refresh)."""

    def invalidate(self) -> None:
        """Drop any cached token so the next ``get_token`` remints."""


@dataclass
class StaticTokenProvider:
    token: str

    def get_token(self, *, valid_for: float = 0.0) -> str:
        return self.token

    def invalidate(self) -> None:
        return None


@dataclass
class CallableTokenProvider:
    """Wrap ``Callable[[], str]`` (e.g. ``GitHubAppAuth.get_token``)."""

    getter: Callable[..., str]

    def get_token(self, *, valid_for: float = 0.0) -> str:
        try:
            return self.getter(valid_for=valid_for)
        except TypeError:
            return self.getter()

    def invalidate(self) -> None:
        return None


@dataclass
class GitHubReleaseAsset:
    id: int
    name: str
    browser_download_url: str = ""


@dataclass
class GitHubRelease:
    id: int
    tag_name: str
    name: str = ""
    body: str = ""
    prerelease: bool = False
    target_commitish: str = ""
    upload_url: str = ""
    assets: List[GitHubReleaseAsset] = field(default_factory=list)


class GitHubReleaseClient:
    def __init__(
        self,
        token_or_provider: Union[str, TokenProvider, Callable[[], str]],
        *,
        timeout: float = 60.0,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        if isinstance(token_or_provider, str):
            self._tokens: TokenProvider = StaticTokenProvider(token=token_or_provider)
        elif callable(token_or_provider) and not hasattr(token_or_provider, "get_token"):
            self._tokens = CallableTokenProvider(getter=token_or_provider)
        else:
            self._tokens = token_or_provider  # type: ignore[assignment]
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._ensure_auth()

    def _ensure_auth(self, *, valid_for: float = 0.0) -> None:
        token = self._tokens.get_token(valid_for=valid_for)
        self._http.headers["Authorization"] = f"Bearer {token}"

    def _invalidate_token(self) -> None:
        invalidate = getattr(self._tokens, "invalidate", None)
        if callable(invalidate):
            invalidate()

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "GitHubReleaseClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def list_releases(self, owner: str, repo: str, *, page_size: int = 50) -> List[GitHubRelease]:
        releases: List[GitHubRelease] = []
        page = 1
        while True:
            self._ensure_auth()
            response = self._http.get(
                f"/repos/{owner}/{repo}/releases",
                params={"per_page": page_size, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            for item in batch:
                releases.append(self._parse_release(item))
            if len(batch) < page_size:
                break
            page += 1
        return releases

    def get_tag_commit_sha(self, owner: str, repo: str, tag: str) -> Optional[str]:
        """Return commit SHA for ``tag``, or ``None`` if the tag does not exist on GitHub."""
        self._ensure_auth()
        response = self._http.get(f"/repos/{owner}/{repo}/commits/{tag}")
        if response.status_code == 404:
            return None
        if response.status_code == 422:
            try:
                body = response.json()
            except ValueError:
                body = {}
            message = str(body.get("message") or "")
            if "no commit found" in message.lower():
                return None
        response.raise_for_status()
        data = response.json()
        sha = data.get("sha")
        return str(sha) if sha else None

    def commit_exists(self, owner: str, repo: str, sha: str) -> bool:
        """Return True when ``sha`` resolves to a commit on GitHub."""
        ref = (sha or "").strip()
        if not ref:
            return False
        self._ensure_auth()
        response = self._http.get(f"/repos/{owner}/{repo}/commits/{ref}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True

    def create_release(
        self,
        owner: str,
        repo: str,
        *,
        tag_name: str,
        name: str,
        body: str,
        target_commitish: str,
        prerelease: bool,
    ) -> GitHubRelease:
        self._ensure_auth()
        payload = {
            "tag_name": tag_name,
            "name": name,
            "body": body,
            "target_commitish": target_commitish,
            "prerelease": prerelease,
        }
        response = self._http.post(f"/repos/{owner}/{repo}/releases", json=payload)
        response.raise_for_status()
        return self._parse_release(response.json())

    def update_release(
        self,
        owner: str,
        repo: str,
        release_id: int,
        *,
        name: str,
        body: str,
        prerelease: bool,
    ) -> GitHubRelease:
        self._ensure_auth()
        payload = {
            "name": name,
            "body": body,
            "prerelease": prerelease,
        }
        response = self._http.patch(
            f"/repos/{owner}/{repo}/releases/{release_id}",
            json=payload,
        )
        response.raise_for_status()
        return self._parse_release(response.json())

    def upload_asset(
        self,
        upload_url: str,
        *,
        file_name: str,
        content: Union[bytes, Path],
        upload_timeout: float,
        owner: str = "",
        repo: str = "",
        release_id: int = 0,
    ) -> None:
        """Upload a release asset via ``uploads.github.com``.

        ``content`` may be ``bytes`` or a filesystem ``Path`` (streamed from disk
        with an explicit ``Content-Length`` so large assets need not fit in RAM).

        Installation tokens last ~1h. The token is reminted when remaining life
        cannot cover ``upload_timeout``. A 401 invalidates the cache and retries
        once (expired token); a second 401 is raised as-is.
        """
        if release_id and owner and repo:
            url = self._release_asset_upload_url(owner, repo, release_id, file_name)
        else:
            url = upload_url.split("{", 1)[0].rstrip("?")
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}name={httpx.QueryParams({'name': file_name})['name']}"

        self._ensure_auth(valid_for=upload_timeout)
        response = self._post_release_asset(
            url, content=content, upload_timeout=upload_timeout
        )
        if response.status_code == 401:
            self._invalidate_token()
            self._ensure_auth(valid_for=upload_timeout)
            response = self._post_release_asset(
                url, content=content, upload_timeout=upload_timeout
            )
        if response.status_code == 422 and "already_exists" in response.text:
            return
        response.raise_for_status()

    def _post_release_asset(
        self,
        url: str,
        *,
        content: Union[bytes, Path],
        upload_timeout: float,
    ) -> httpx.Response:
        headers = {
            "Authorization": self._http.headers["Authorization"],
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/octet-stream",
        }
        if isinstance(content, Path):
            headers["Content-Length"] = str(content.stat().st_size)
            with content.open("rb") as body:
                return self._http.post(
                    url,
                    content=body,
                    headers=headers,
                    timeout=upload_timeout,
                )
        return self._http.post(
            url,
            content=content,
            headers=headers,
            timeout=upload_timeout,
        )

    @staticmethod
    def _release_asset_upload_url(owner: str, repo: str, release_id: int, file_name: str) -> str:
        name = httpx.QueryParams({"name": file_name})["name"]
        return (
            f"https://uploads.github.com/repos/{owner}/{repo}/releases/{release_id}/assets"
            f"?name={name}"
        )

    @staticmethod
    def _parse_release(data: Dict[str, Any]) -> GitHubRelease:
        assets = [
            GitHubReleaseAsset(
                id=int(asset["id"]),
                name=str(asset.get("name") or ""),
                browser_download_url=str(asset.get("browser_download_url") or ""),
            )
            for asset in data.get("assets") or []
            if asset.get("name")
        ]
        return GitHubRelease(
            id=int(data["id"]),
            tag_name=str(data.get("tag_name") or ""),
            name=str(data.get("name") or ""),
            body=str(data.get("body") or ""),
            prerelease=bool(data.get("prerelease")),
            target_commitish=str(data.get("target_commitish") or ""),
            upload_url=str(data.get("upload_url") or ""),
            assets=assets,
        )
