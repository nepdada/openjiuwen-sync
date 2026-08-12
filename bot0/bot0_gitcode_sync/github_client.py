"""GitHub REST helpers for Bot 0 post-sync actions."""

from __future__ import annotations

from typing import Any, Callable, Union
from urllib.parse import quote

import httpx

from shared.utils.sha import normalize_sha

TokenProvider = Callable[[], str]

_MERGE_FALLBACK_STATUS = frozenset({405, 422})


MERGE_COMMENT_BODY = """🤖 This pull request has been merged, and the target branch is up to date."""

GITCODE_MIRROR_LABEL = "check-successful"


class GitHubSyncClient:
    def __init__(self, token: Union[str, TokenProvider], *, timeout: float = 60.0) -> None:
        if callable(token):
            self._token_provider: TokenProvider = token
        else:
            static = str(token)
            self._token_provider = lambda: static
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            event_hooks={"request": [self._inject_auth]},
        )

    def _inject_auth(self, request: httpx.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"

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

    def get_repo(self, github_repo: str) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}")
        response.raise_for_status()
        return response.json()

    def repo_owner_login(self, github_repo: str) -> str:
        data = self.get_repo(github_repo)
        owner = data.get("owner") or {}
        login = owner.get("login")
        if not login:
            raise ValueError(f"unable to resolve owner login for {github_repo}")
        return str(login)

    def repo_parent_full_name(self, github_repo: str) -> str:
        data = self.get_repo(github_repo)
        parent = data.get("parent") or {}
        full_name = parent.get("full_name")
        return str(full_name).strip() if full_name else ""

    def branch_exists(self, github_repo: str, branch: str) -> bool:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/branches/{branch}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True

    def get_branch_sha(self, github_repo: str, branch: str) -> str | None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/branches/{branch}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        commit = response.json().get("commit") or {}
        sha = commit.get("sha")
        return normalize_sha(str(sha)) if sha else None

    def find_pull_request_by_head(
        self,
        github_repo: str,
        head: str,
        *,
        state: str = "all",
    ) -> int | None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(
            f"/repos/{owner}/{repo}/pulls",
            params={"head": head, "state": state, "per_page": 1},
        )
        response.raise_for_status()
        items = response.json()
        if not isinstance(items, list) or not items:
            return None
        number = items[0].get("number")
        return int(number) if number is not None else None

    @staticmethod
    def http_error_detail(exc: httpx.HTTPStatusError) -> str:
        response = exc.response
        if response is None:
            return str(exc)
        return GitHubSyncClient._response_json_message(response, fallback=str(exc))

    @staticmethod
    def _response_json_message(response: httpx.Response, *, fallback: str = "") -> str:
        try:
            payload = response.json()
        except ValueError:
            return (response.text or fallback).strip()
        message = payload.get("message") or fallback
        errors = payload.get("errors")
        if errors:
            return f"{message}; errors={errors}"
        return str(message)

    def get_pull_request(self, github_repo: str, github_pr: int) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/pulls/{github_pr}")
        response.raise_for_status()
        return response.json()

    def repo_exists(self, github_repo: str) -> bool:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True

    def create_fork(
        self,
        upstream_repo: str,
        *,
        organization: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        owner, repo = self.split_repo(upstream_repo)
        payload: dict[str, Any] = {}
        if organization:
            payload["organization"] = organization
        if name:
            payload["name"] = name
        response = self._http.post(
            f"/repos/{owner}/{repo}/forks",
            json=payload or None,
        )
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

    def merge_pull_request_single_method(
        self,
        github_repo: str,
        github_pr: int,
        *,
        merge_method: str = "merge",
    ) -> str:
        """Merge using only ``merge_method``; no fallback to squash/rebase."""
        try:
            self._merge_pull_request_once(github_repo, github_pr, merge_method=merge_method)
            return merge_method
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if status in _MERGE_FALLBACK_STATUS and self.is_pr_merged(github_repo, github_pr):
                return merge_method
            raise

    def create_pull_request(
        self,
        github_repo: str,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
        maintainer_can_modify: bool = False,
    ) -> int:
        # Cross-fork PRs default to granting upstream maintainers write on the
        # fork head ("fork_collab"). A GitHub App installed only on the upstream
        # org cannot grant that on a personal fork → 422 fork_collab. Bot0 export
        # always creates openJiuwen-ai ← openjiuwenai/... PRs, so leave it off.
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/pulls",
            json={
                "title": title,
                "head": head,
                "body": body,
                "base": base,
                "maintainer_can_modify": maintainer_can_modify,
            },
        )
        if response.status_code == 422:
            detail = self._pull_create_error_detail(response)
            raise httpx.HTTPStatusError(
                detail,
                request=response.request,
                response=response,
            )
        response.raise_for_status()
        return int(response.json()["number"])

    @staticmethod
    def _pull_create_error_detail(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return (response.text or "GitHub pull create failed").strip()
        message = str(payload.get("message") or "GitHub pull create failed")
        errors = payload.get("errors")
        if errors:
            return f"{message}; errors={errors}"
        return message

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

    def compare_refs(self, github_repo: str, *, base: str, head: str) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/compare/{base}...{head}")
        response.raise_for_status()
        return response.json()

    def commits_ahead(self, github_repo: str, *, base: str, head: str) -> int:
        try:
            data = self.compare_refs(github_repo, base=base, head=head)
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return 0
            raise
        return int(data.get("ahead_by") or 0)

    def list_issue_comments(self, github_repo: str, github_pr: int) -> list[dict[str, Any]]:
        owner, repo = self.split_repo(github_repo)
        page = 1
        comments: list[dict[str, Any]] = []
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            comments.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        return comments

    def create_pr_comment(
        self,
        github_repo: str,
        github_pr: int,
        body: str,
        *,
        in_reply_to: int | None = None,
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {"body": body}
        if in_reply_to is not None:
            payload["in_reply_to"] = in_reply_to
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
            json=payload,
        )
        response.raise_for_status()
        return int(response.json()["id"])

    def create_pull_review_comment(
        self,
        github_repo: str,
        github_pr: int,
        body: str,
        *,
        commit_id: str,
        path: str,
        line: int,
        start_line: int = 0,
        in_reply_to: int | None = None,
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {"body": body}
        if in_reply_to is not None:
            payload["in_reply_to"] = in_reply_to
        else:
            payload.update(
                {
                    "commit_id": commit_id,
                    "path": path,
                    "line": line,
                    "side": "RIGHT",
                },
            )
            if start_line and start_line < line:
                payload["start_line"] = start_line
                payload["start_side"] = "RIGHT"
        response = self._http.post(
            f"/repos/{owner}/{repo}/pulls/{github_pr}/comments",
            json=payload,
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

    def update_pull_request(
        self,
        github_repo: str,
        github_pr: int,
        *,
        title: str | None = None,
        body: str | None = None,
    ) -> None:
        payload: dict[str, str] = {}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if not payload:
            return
        owner, repo = self.split_repo(github_repo)
        response = self._http.patch(
            f"/repos/{owner}/{repo}/pulls/{github_pr}",
            json=payload,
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

    def delete_branch(self, github_repo: str, branch: str) -> bool:
        """Delete a branch ref. Returns True when the branch is gone.

        Branch names with ``/`` (e.g. ``feat/x``) are encoded as a single ref
        path segment: ``heads%2Ffeat%2Fx``.
        """
        owner, repo = self.split_repo(github_repo)
        ref = quote(f"heads/{branch}", safe="")
        response = self._http.delete(f"/repos/{owner}/{repo}/git/refs/{ref}")
        if response.status_code == 204:
            return True
        if response.status_code == 404:
            return True
        if response.status_code == 422:
            detail = self._response_json_message(response).lower()
            if "reference does not exist" in detail:
                return True
        response.raise_for_status()
        return True

    @staticmethod
    def head_sha_from_pr(data: dict[str, Any]) -> str | None:
        head = data.get("head") or {}
        sha = head.get("sha")
        return normalize_sha(str(sha)) if sha else None
