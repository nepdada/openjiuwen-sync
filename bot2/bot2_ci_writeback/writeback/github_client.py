"""GitHub PR REST helpers for writeback."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional, Union
from urllib.parse import parse_qs, urlparse

import httpx

from shared.logging.console import log
from shared.utils.sha import normalize_sha

TokenProvider = Callable[[], str]

# GitHub Link header: <url?page=N>; rel="last"
_LINK_LAST_RE = re.compile(r"<([^>]+)>;\s*rel=\"last\"", re.IGNORECASE)


def _parse_link_last_page(link_header: Optional[str]) -> Optional[int]:
    """Return the ``page`` from ``rel="last"`` in a GitHub Link header, if any."""
    if not link_header:
        return None
    match = _LINK_LAST_RE.search(link_header)
    if not match:
        return None
    query = parse_qs(urlparse(match.group(1)).query)
    pages = query.get("page")
    if not pages:
        return None
    try:
        return int(pages[0])
    except (TypeError, ValueError):
        return None


def _as_dict_items(batch: object) -> list[dict[str, Any]]:
    if not isinstance(batch, list):
        return []
    return [item for item in batch if isinstance(item, dict)]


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
    def __init__(
        self,
        token: Union[str, TokenProvider],
        *,
        timeout: float = 60.0,
    ) -> None:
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

    def update_issue_comment(
        self,
        github_repo: str,
        github_comment_id: int,
        body: str,
    ) -> None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.patch(
            f"/repos/{owner}/{repo}/issues/comments/{github_comment_id}",
            json={"body": body},
        )
        response.raise_for_status()

    def update_pull_review_comment(
        self,
        github_repo: str,
        github_comment_id: int,
        body: str,
    ) -> None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.patch(
            f"/repos/{owner}/{repo}/pulls/comments/{github_comment_id}",
            json={"body": body},
        )
        response.raise_for_status()

    def delete_issue_comment_in_repo(
        self, github_repo: str, github_comment_id: int
    ) -> None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.delete(
            f"/repos/{owner}/{repo}/issues/comments/{github_comment_id}",
        )
        if response.status_code == 404:
            return
        response.raise_for_status()

    def list_labels(self, github_repo: str, github_pr: int) -> list[str]:
        owner, repo = self.split_repo(github_repo)
        names: list[str] = []
        page = 1
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/issues/{github_pr}/labels",
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list):
                break
            for item in batch:
                if isinstance(item, dict) and item.get("name"):
                    names.append(str(item["name"]))
            if len(batch) < 100:
                break
            page += 1
        return names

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

    def _list_all_comment_pages(self, path: str) -> list[dict[str, Any]]:
        """Full oldest-first pagination (no newest cap)."""
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            response = self._http.get(path, params={"per_page": 100, "page": page})
            response.raise_for_status()
            batch = response.json()
            items = _as_dict_items(batch)
            if not items:
                break
            results.extend(items)
            if not isinstance(batch, list) or len(batch) < 100:
                break
            page += 1
        return results

    def _list_newest_n_via_last_pages(
        self,
        path: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Fetch only trailing pages of an ascending (oldest-first) comment list.

        Issue comments always ascend by id; jumping via ``rel="last"`` avoids
        walking the entire history when only newest-N is needed.
        """
        per_page = 100
        response = self._http.get(path, params={"per_page": per_page, "page": 1})
        response.raise_for_status()
        first_batch = response.json()
        first_items = _as_dict_items(first_batch)
        if not first_items:
            return []
        last_page = _parse_link_last_page(response.headers.get("Link"))
        # Single page, or Link missing on a short page → trailing N from page 1.
        if last_page is None or last_page <= 1:
            if last_page is None and isinstance(first_batch, list) and len(first_batch) >= per_page:
                # Full page without Link (proxy stripped?): fall back to full scan.
                all_items = list(first_items)
                page = 2
                while True:
                    response = self._http.get(
                        path, params={"per_page": per_page, "page": page}
                    )
                    response.raise_for_status()
                    batch = response.json()
                    items = _as_dict_items(batch)
                    if not items:
                        break
                    all_items.extend(items)
                    if not isinstance(batch, list) or len(batch) < per_page:
                        break
                    page += 1
                return all_items[-limit:] if len(all_items) > limit else all_items
            return first_items[-limit:] if len(first_items) > limit else first_items

        collected: list[dict[str, Any]] = []
        page = last_page
        while page >= 1 and len(collected) < limit:
            if page == 1:
                page_items = first_items
            else:
                response = self._http.get(
                    path, params={"per_page": per_page, "page": page}
                )
                response.raise_for_status()
                page_items = _as_dict_items(response.json())
            collected = page_items + collected
            page -= 1
        return collected[-limit:] if len(collected) > limit else collected

    def _list_newest_n_via_created_desc(
        self,
        path: str,
        limit: int,
    ) -> Optional[list[dict[str, Any]]]:
        """Fetch newest-N using ``sort=created&direction=desc`` when the API honors it.

        Returns ``None`` if the response looks oldest-first (sort ignored), so the
        caller can fall back to last-page jump.
        """
        results: list[dict[str, Any]] = []
        page = 1
        while len(results) < limit:
            response = self._http.get(
                path,
                params={
                    "per_page": 100,
                    "page": page,
                    "sort": "created",
                    "direction": "desc",
                },
            )
            response.raise_for_status()
            batch = response.json()
            items = _as_dict_items(batch)
            if not items:
                break
            # Heuristic: ids should not be strictly ascending on a desc page.
            if len(items) >= 2:
                first_id = items[0].get("id")
                last_id = items[-1].get("id")
                if (
                    isinstance(first_id, int)
                    and isinstance(last_id, int)
                    and first_id < last_id
                ):
                    return None
            results.extend(items)
            if not isinstance(batch, list) or len(batch) < 100:
                break
            page += 1
        newest = results[:limit]
        # Match ascending-list semantics: oldest-first among the newest N.
        return list(reversed(newest))

    def _list_paginated_comments(
        self,
        path: str,
        *,
        newest_limit: int = 0,
        prefer_created_desc: bool = False,
    ) -> list[dict[str, Any]]:
        """List comments with optional newest-N cap (oldest-first return order).

        When ``newest_limit`` is set we avoid full history walks: prefer
        created-desc for review-comment endpoints that support it, otherwise
        jump to ``rel="last"`` pages of the ascending stream.
        """
        limit = max(0, int(newest_limit))
        if limit <= 0:
            return self._list_all_comment_pages(path)
        if prefer_created_desc:
            desc_items = self._list_newest_n_via_created_desc(path, limit)
            if desc_items is not None:
                return desc_items
        return self._list_newest_n_via_last_pages(path, limit)

    def list_issue_comments(
        self,
        github_repo: str,
        github_pr: int,
        *,
        newest_limit: int = 0,
    ) -> list[dict[str, Any]]:
        owner, repo = self.split_repo(github_repo)
        # Per-issue comments have no sort/direction — always ascending by id.
        return self._list_paginated_comments(
            f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
            newest_limit=newest_limit,
        )

    def list_review_comments(
        self,
        github_repo: str,
        github_pr: int,
        *,
        newest_limit: int = 0,
    ) -> list[dict[str, Any]]:
        owner, repo = self.split_repo(github_repo)
        return self._list_paginated_comments(
            f"/repos/{owner}/{repo}/pulls/{github_pr}/comments",
            newest_limit=newest_limit,
            prefer_created_desc=True,
        )
    def list_reviews(self, github_repo: str, github_pr: int) -> list[dict[str, Any]]:
        owner, repo = self.split_repo(github_repo)
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/pulls/{github_pr}/reviews",
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
            page += 1
        return results

    def list_review_comments_for_review(
        self, github_repo: str, github_pr: int, review_id: int
    ) -> list[dict[str, Any]]:
        owner, repo = self.split_repo(github_repo)
        results: list[dict[str, Any]] = []
        page = 1
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/pulls/{github_pr}/reviews/{review_id}/comments",
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            results.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
            page += 1
        return results

    def graphql(self, query: str, variables: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        response = self._http.post(
            "/graphql",
            json={"query": query, "variables": variables or {}},
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError("github graphql: invalid response")
        errors = payload.get("errors")
        if errors:
            raise RuntimeError(f"github graphql errors: {errors}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("github graphql: missing data")
        return data

    def find_review_thread_id_for_comment(
        self, github_repo: str, github_pr: int, github_comment_id: int
    ) -> Optional[str]:
        """Return GraphQL thread node id (PRRT_…) for a review comment database id."""
        owner, repo = self.split_repo(github_repo)
        query = """
        query($owner: String!, $repo: String!, $number: Int!) {
          repository(owner: $owner, name: $repo) {
            pullRequest(number: $number) {
              reviewThreads(first: 100) {
                nodes {
                  id
                  comments(first: 1) {
                    nodes { databaseId }
                  }
                }
              }
            }
          }
        }
        """
        data = self.graphql(
            query,
            {"owner": owner, "repo": repo, "number": int(github_pr)},
        )
        pr = ((data.get("repository") or {}).get("pullRequest") or {})
        nodes = ((pr.get("reviewThreads") or {}).get("nodes") or [])
        target = int(github_comment_id)
        for node in nodes:
            if not isinstance(node, dict):
                continue
            comments = ((node.get("comments") or {}).get("nodes") or [])
            for comment in comments:
                if not isinstance(comment, dict):
                    continue
                try:
                    database_id = int(comment.get("databaseId"))
                except (TypeError, ValueError):
                    continue
                if database_id == target:
                    thread_id = str(node.get("id") or "").strip()
                    return thread_id or None
        return None

    def set_review_thread_resolved(self, thread_id: str, *, resolved: bool) -> None:
        mutation = (
            "resolveReviewThread" if resolved else "unresolveReviewThread"
        )
        query = f"""
        mutation($id: ID!) {{
          {mutation}(input: {{threadId: $id}}) {{
            thread {{ id isResolved }}
          }}
        }}
        """
        self.graphql(query, {"id": str(thread_id)})
