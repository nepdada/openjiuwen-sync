"""GitHub REST helpers for Bot 0 post-sync actions."""

from __future__ import annotations

from typing import Any

import httpx

from shared.utils.sha import normalize_sha

_MERGE_FALLBACK_STATUS = frozenset({405, 422})


MERGE_COMMENT_BODY = """🤖 This repository uses GitCode as the source of truth.

The corresponding GitCode Pull Request has been merged successfully.

The latest code has already been synchronized from GitCode to GitHub."""


class GitHubSyncClient:
    def __init__(self, token: str, *, timeout: float = 60.0) -> None:
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubSyncClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def split_repo(full_name: str) -> tuple[str, str]:
        if "/" not in full_name:
            raise ValueError(f"invalid github_repo: {full_name}")
        owner, repo = full_name.split("/", 1)
        return owner, repo

    def get_pull_request(self, github_repo: str, github_pr: int) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/pulls/{github_pr}")
        response.raise_for_status()
        return response.json()

    def get_pr_state(self, github_repo: str, github_pr: int) -> str | None:
        data = self.get_pull_request(github_repo, github_pr)
        state = data.get("state")
        return str(state).strip().lower() if state else None

    def is_pr_open(self, github_repo: str, github_pr: int) -> bool:
        return self.get_pr_state(github_repo, github_pr) == "open"

    def is_pr_merged(self, github_repo: str, github_pr: int) -> bool:
        data = self.get_pull_request(github_repo, github_pr)
        return bool(data.get("merged"))

    def merge_pull_request(
        self,
        github_repo: str,
        github_pr: int,
        *,
        fallback_merge_method: str | None = None,
        commit_title: str | None = None,
        commit_message: str | None = None,
    ) -> str:
        """Merge an open pull request.

        Always tries ``merge`` first, then ``fallback_merge_method`` when set and
        different. Returns the merge method that succeeded.
        """
        methods: list[str] = ["merge"]
        if fallback_merge_method and fallback_merge_method != "merge":
            methods.append(fallback_merge_method)

        last_exc: httpx.HTTPStatusError | None = None
        for index, merge_method in enumerate(methods):
            try:
                self._merge_pull_request_once(
                    github_repo,
                    github_pr,
                    merge_method=merge_method,
                    commit_title=commit_title,
                    commit_message=commit_message,
                )
                return merge_method
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if status in _MERGE_FALLBACK_STATUS and index < len(methods) - 1:
                    last_exc = exc
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def _merge_pull_request_once(
        self,
        github_repo: str,
        github_pr: int,
        *,
        merge_method: str,
        commit_title: str | None = None,
        commit_message: str | None = None,
    ) -> None:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {"merge_method": merge_method}
        if commit_title:
            payload["commit_title"] = commit_title
        if commit_message:
            payload["commit_message"] = commit_message
        response = self._http.put(
            f"/repos/{owner}/{repo}/pulls/{github_pr}/merge",
            json=payload,
        )
        if response.status_code in {200, 201, 204}:
            return
        if response.status_code == 405 and self.is_pr_merged(github_repo, github_pr):
            return
        response.raise_for_status()

    def create_pr_comment(self, github_repo: str, github_pr: int, body: str) -> int:
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
            json={"body": body},
        )
        response.raise_for_status()
        return int(response.json()["id"])

    def close_pull_request(self, github_repo: str, github_pr: int) -> None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.patch(
            f"/repos/{owner}/{repo}/pulls/{github_pr}",
            json={"state": "closed"},
        )
        response.raise_for_status()

    def add_labels(self, github_repo: str, github_pr: int, labels: list[str]) -> list[str]:
        if not labels:
            return []
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/labels",
            json={"labels": labels},
        )
        response.raise_for_status()
        applied = response.json()
        return [str(item.get("name") or "") for item in applied if item.get("name")]

    @staticmethod
    def head_sha_from_pr(data: dict[str, Any]) -> str | None:
        head = data.get("head") or {}
        sha = head.get("sha")
        return normalize_sha(str(sha)) if sha else None
