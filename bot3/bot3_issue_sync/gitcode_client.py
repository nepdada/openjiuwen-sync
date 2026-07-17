"""Minimal GitCode REST client for enriching newly-created mirror issues.

Bot3 is webhook-primary, but issue ``open`` webhooks frequently omit
labels/priority/issue_type (they are populated slightly later) and do not carry
historical comments. When Bot3 first creates a GitHub issue it calls this client
to fetch the authoritative issue detail and its full comment history from
GitCode, so the mirror reflects reality regardless of webhook timing.
"""

from __future__ import annotations

from typing import Any

import httpx

from shared.retry import retry_call

GITCODE_API_BASE = "https://api.gitcode.com/api/v5"


def _is_transient_gitcode_error(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or 500 <= status < 600
    return False


class GitCodeIssuesClient:
    """Read-only GitCode Issues/Comments client (Bearer token auth)."""

    def __init__(
        self,
        token: str,
        *,
        timeout: float = 60.0,
        retry_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
        base_url: str = GITCODE_API_BASE,
    ) -> None:
        self._token = token
        self._retry_attempts = retry_attempts
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitCodeIssuesClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        result = self._request(
            "GET", f"/repos/{self._repo_path(repo)}/issues/{int(number)}"
        )
        return result if isinstance(result, dict) else {}

    def list_issue_comments(
        self,
        repo: str,
        number: int,
        *,
        per_page: int = 100,
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        path = f"/repos/{self._repo_path(repo)}/issues/{int(number)}/comments"
        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self._request(
                "GET",
                path,
                params={"per_page": str(per_page), "page": str(page)},
            )
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < per_page:
                break
        return results

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        def send() -> Any:
            response = self._http.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

        return retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=_is_transient_gitcode_error,
        )

    @staticmethod
    def _repo_path(repo: str) -> str:
        owner, separator, name = repo.strip().partition("/")
        if not separator or not owner or not name or "/" in name:
            raise ValueError(f"invalid gitcode repo: {repo}")
        return f"{owner}/{name}"
