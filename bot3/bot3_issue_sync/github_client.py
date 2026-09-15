"""GitHub REST client limited to Issue and Issue Comment APIs."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import time
from typing import Any, Callable

import httpx

from shared.logging.console import log
from shared.retry import is_transient_github_error, retry_call

TokenProvider = Callable[[], str]


class GitHubIssuesClient:
    """Make bounded, retried GitHub Issues API requests."""

    def __init__(
        self,
        token_provider: TokenProvider,
        *,
        timeout: float = 60.0,
        retry_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._retry_attempts = retry_attempts
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/vnd.github+json",
                # Issue Types require a recent API version; older dates silently ignore ``type``.
                "X-GitHub-Api-Version": "2026-03-10",
            },
            event_hooks={"request": [self._inject_auth]},
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubIssuesClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def create_issue(self, repo: str, title: str, body: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues",
            json={"title": title, "body": body},
        )

    def create_issue_comment(
        self, repo: str, issue_number: int, body: str
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues/{int(issue_number)}/comments",
            json={"body": body},
        )

    def update_issue(
        self,
        repo: str,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
        labels: list[str] | None = None,
        type: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            key: value
            for key, value in {"title": title, "body": body, "state": state}.items()
            if value is not None
        }
        if labels is not None:
            payload["labels"] = labels
        if type is not None:
            payload["type"] = type
        if not payload:
            raise ValueError("update_issue requires at least one field")
        return self._request(
            "PATCH",
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}",
            json=payload,
        )

    def add_labels(self, repo: str, number: int, labels: list[str]) -> list[str]:
        """Add labels without replacing the existing set."""
        if not labels:
            return []
        applied = self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues/{int(number)}/labels",
            json={"labels": list(labels)},
        )
        if not isinstance(applied, list):
            return list(labels)
        return [
            str(item.get("name"))
            for item in applied
            if isinstance(item, dict) and item.get("name")
        ]

    def get_issue_labels(self, repo: str, number: int) -> list[str]:
        """Current label names on the issue (GitHub is authoritative for its own)."""
        issue = self._request(
            "GET", f"/repos/{self._repo_path(repo)}/issues/{int(number)}"
        )
        raw = issue.get("labels") if isinstance(issue, dict) else None
        if not isinstance(raw, list):
            return []
        names: list[str] = []
        for item in raw:
            name = item.get("name") if isinstance(item, dict) else item
            if isinstance(name, str) and name.strip():
                names.append(name)
        return names

    def remove_label(self, repo: str, number: int, name: str) -> None:
        """Remove one label; treat missing (404) as success."""
        label = name.strip()
        if not label:
            return

        def send() -> None:
            response = self._http.delete(
                f"/repos/{self._repo_path(repo)}/issues/{int(number)}/labels/"
                f"{quote(label, safe='')}"
            )
            if response.status_code == 404:
                return
            if response.status_code == 429:
                self._honor_retry_after(response)
            response.raise_for_status()

        retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=is_transient_github_error,
        )

    def close_issue(self, repo: str, number: int) -> dict[str, Any]:
        return self.update_issue(repo, number, state="closed")

    def reopen_issue(self, repo: str, number: int) -> dict[str, Any]:
        return self.update_issue(repo, number, state="open")

    def create_comment(self, repo: str, issue_number: int, body: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/repos/{self._repo_path(repo)}/issues/{int(issue_number)}/comments",
            json={"body": body},
        )

    def update_comment(self, repo: str, comment_id: int, body: str) -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/repos/{self._repo_path(repo)}/issues/comments/{int(comment_id)}",
            json={"body": body},
        )

    def delete_comment(self, repo: str, comment_id: int) -> None:
        """Delete an issue comment; treat missing (404) as success."""

        def send() -> None:
            response = self._http.delete(
                f"/repos/{self._repo_path(repo)}/issues/comments/{int(comment_id)}"
            )
            if response.status_code == 404:
                return
            if response.status_code == 429:
                self._honor_retry_after(response)
            response.raise_for_status()

        retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=is_transient_github_error,
        )
    def list_issues(
        self,
        repo: str,
        *,
        state: str = "all",
        per_page: int = 100,
        max_pages: int = 5,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        """List issues/PRs starting at ``page`` (1-based)."""
        return self._list(
            f"/repos/{self._repo_path(repo)}/issues",
            params={"state": state},
            per_page=per_page,
            max_pages=max_pages,
            start_page=page,
        )

    def list_issue_comments(
        self,
        repo: str,
        issue_number: int,
        *,
        per_page: int = 100,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        return self._list(
            f"/repos/{self._repo_path(repo)}/issues/{int(issue_number)}/comments",
            per_page=per_page,
            max_pages=max_pages,
        )

    def _list(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        per_page: int,
        max_pages: int,
        start_page: int = 1,
    ) -> list[dict[str, Any]]:
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if max_pages < 1:
            raise ValueError("max_pages must be >= 1")
        if start_page < 1:
            raise ValueError("start_page must be >= 1")

        results: list[dict[str, Any]] = []
        for offset in range(max_pages):
            page = start_page + offset
            page_params = {**(params or {}), "per_page": str(per_page), "page": str(page)}
            batch = self._request("GET", path, params=page_params)
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < per_page:
                break
        return results

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        def send() -> Any:
            response = self._http.request(method, path, **kwargs)
            if response.status_code == 429:
                self._honor_retry_after(response)
            response.raise_for_status()
            return response.json()

        def on_retry(attempt: int, exc: BaseException) -> None:
            log(
                "github",
                f"{method} {path} transient error (attempt {attempt}/"
                f"{self._retry_attempts}): {type(exc).__name__}: "
                f"{str(exc)[:120]}",
            )

        return retry_call(
            send,
            max_attempts=self._retry_attempts,
            should_retry=is_transient_github_error,
            on_retry=on_retry,
        )

    def _inject_auth(self, request: httpx.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"

    @staticmethod
    def _repo_path(repo: str) -> str:
        owner, separator, name = repo.strip().partition("/")
        if not separator or not owner or not name or "/" in name:
            raise ValueError(f"invalid github repo: {repo}")
        return f"{owner}/{name}"

    @staticmethod
    def _honor_retry_after(response: httpx.Response) -> None:
        value = response.headers.get("Retry-After")
        if not value:
            return
        try:
            delay = max(0.0, float(value))
        except ValueError:
            try:
                delay = max(
                    0.0,
                    (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds(),
                )
            except (TypeError, ValueError):
                return
        time.sleep(delay)
