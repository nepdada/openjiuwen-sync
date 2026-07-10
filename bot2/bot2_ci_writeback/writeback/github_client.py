"""GitHub PR REST helpers for writeback."""

from __future__ import annotations

from typing import Any, Optional

import httpx

from shared.logging.console import log
from shared.utils.sha import normalize_sha


def _log_github_response_error(
    response: httpx.Response,
    *,
    context: str,
    github_repo: str,
    github_pr: int,
) -> None:
    if response.status_code not in {403, 422}:
        return
    try:
        detail = response.json()
    except Exception:
        detail = response.text
    log(
        "bot2",
        f"github {context} {response.status_code} {github_repo}#{github_pr}: {detail}",
    )


class GitHubWritebackClient:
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

    def __enter__(self) -> "GitHubWritebackClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def split_repo(full_name: str) -> tuple[str, str]:
        if "/" not in full_name:
            raise ValueError(f"invalid github_repo: {full_name}")
        owner, repo = full_name.split("/", 1)
        return owner, repo

    def get_pull_request(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        response = self._http.get(f"/repos/{owner}/{repo}/pulls/{number}")
        response.raise_for_status()
        return response.json()

    def get_pr_state(self, github_repo: str, github_pr: int) -> Optional[str]:
        owner, repo = self.split_repo(github_repo)
        try:
            data = self.get_pull_request(owner, repo, github_pr)
        except Exception as exc:
            log(
                "bot2",
                f"github PR state lookup failed {github_repo}#{github_pr}: {exc}",
            )
            return None
        state = data.get("state")
        return str(state).strip().lower() if state else None

    def is_pr_open(self, github_repo: str, github_pr: int) -> bool:
        state = self.get_pr_state(github_repo, github_pr)
        if state is None:
            # API/permission errors must not be treated as closed — that triggers
            # false deferred cleanup on live mirror MRs.
            return True
        return state == "open"

    def is_pr_closed(self, github_repo: str, github_pr: int) -> bool:
        return self.get_pr_state(github_repo, github_pr) == "closed"

    def current_head_sha(self, github_repo: str, github_pr: int) -> Optional[str]:
        owner, repo = self.split_repo(github_repo)
        data = self.get_pull_request(owner, repo, github_pr)
        head = data.get("head") or {}
        sha = head.get("sha")
        return normalize_sha(str(sha)) if sha else None

    def get_pull_file_patch(self, github_repo: str, github_pr: int, path: str) -> str:
        owner, repo = self.split_repo(github_repo)
        page = 1
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/pulls/{github_pr}/files",
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                return ""
            for item in batch:
                if not isinstance(item, dict):
                    continue
                if str(item.get("filename") or "") == path:
                    return str(item.get("patch") or "")
            if len(batch) < 100:
                return ""
            page += 1

    def create_pr_comment(
        self,
        github_repo: str,
        github_pr: int,
        body: str,
        *,
        in_reply_to: Optional[int] = None,
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {"body": body}
        if in_reply_to is not None:
            payload["in_reply_to"] = in_reply_to
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
            json=payload,
        )
        if response.status_code == 403:
            log(
                "bot2",
                f"github comment 403 {github_repo}#{github_pr}: token may lack Issues write "
                f"permission on this repo, or org SSO authorization is missing",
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
        in_reply_to: Optional[int] = None,
        side: str = "RIGHT",
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {"body": body}
        resolved_side = (side or "RIGHT").strip().upper()
        if resolved_side not in {"LEFT", "RIGHT"}:
            resolved_side = "RIGHT"
        if in_reply_to is not None:
            payload["in_reply_to"] = in_reply_to
        else:
            payload.update(
                {
                    "commit_id": commit_id,
                    "path": path,
                    "line": line,
                    "side": resolved_side,
                }
            )
            if start_line and start_line < line:
                payload["start_line"] = start_line
                payload["start_side"] = resolved_side
        response = self._http.post(
            f"/repos/{owner}/{repo}/pulls/{github_pr}/comments",
            json=payload,
        )
        if response.status_code == 403:
            log(
                "bot2",
                f"github review comment 403 {github_repo}#{github_pr}: token may lack "
                f"pull-request write permission on this repo, or org SSO authorization is missing",
            )
        if response.status_code == 422:
            _log_github_response_error(
                response,
                context="review comment",
                github_repo=github_repo,
                github_pr=github_pr,
            )
        response.raise_for_status()
        return int(response.json()["id"])

    def delete_pull_review_comment(self, github_repo: str, github_comment_id: int) -> None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.delete(
            f"/repos/{owner}/{repo}/pulls/comments/{github_comment_id}",
        )
        if response.status_code == 404:
            return
        response.raise_for_status()

    def delete_issue_comment(self, github_comment_id: int) -> None:
        """Delete a PR/issue conversation comment by its global comment id."""
        response = self._http.delete(f"/issues/comments/{github_comment_id}")
        if response.status_code == 404:
            return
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

    def remove_label(self, github_repo: str, github_pr: int, label: str) -> None:
        if not label:
            return
        owner, repo = self.split_repo(github_repo)
        response = self._http.delete(
            f"/repos/{owner}/{repo}/issues/{github_pr}/labels/{label}",
        )
        if response.status_code == 404:
            return
        response.raise_for_status()

    def create_check_run(
        self,
        github_repo: str,
        *,
        name: str,
        head_sha: str,
        status: str,
        conclusion: Optional[str],
        output_title: str,
        output_summary: str,
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {
            "name": name,
            "head_sha": head_sha,
            "status": status,
            "output": {"title": output_title, "summary": output_summary},
        }
        if conclusion:
            payload["conclusion"] = conclusion
        response = self._http.post(f"/repos/{owner}/{repo}/check-runs", json=payload)
        response.raise_for_status()
        return int(response.json()["id"])
