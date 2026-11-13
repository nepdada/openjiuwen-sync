"""GitHub PR readiness checks before mirror sync."""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx

from shared.utils.sha import normalize_sha

CLA_CHECK_NAMES = frozenset({"license/cla", "CLA Assistant"})
MERGEABLE_POLL_ATTEMPTS = 10
MERGEABLE_POLL_INTERVAL_SEC = 2.0


class MergeableTimeoutError(TimeoutError):
    """Raised when GitHub never returns a non-null mergeable field."""


class GitHubPRGate:
    def __init__(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        github_token: str,
        *,
        timeout: float = 60.0,
        skip_cla_check: bool = False,
        skip_checks_gate: bool = False,
    ) -> None:
        self._owner = owner
        self._repo = repo
        self._pr_number = pr_number
        self._skip_cla_check = bool(skip_cla_check)
        self._skip_checks_gate = bool(skip_checks_gate)
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._commit_status_cache: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubPRGate":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_pr(self) -> dict[str, Any]:
        response = self._http.get(f"/repos/{self._owner}/{self._repo}/pulls/{self._pr_number}")
        response.raise_for_status()
        return response.json()

    def wait_for_mergeable(self) -> dict[str, Any]:
        last: dict[str, Any] = {}
        for attempt in range(MERGEABLE_POLL_ATTEMPTS):
            last = self.get_pr()
            if last.get("mergeable") is not None:
                return last
            if attempt < MERGEABLE_POLL_ATTEMPTS - 1:
                time.sleep(MERGEABLE_POLL_INTERVAL_SEC)
        raise MergeableTimeoutError(
            f"mergeable remained null after {MERGEABLE_POLL_ATTEMPTS} polls "
            f"for {self._owner}/{self._repo}#{self._pr_number}"
        )

    def is_mergeable(self, pr: Optional[dict[str, Any]] = None) -> bool:
        """True when PR has no merge conflicts (blocked/unstable branch protection is OK)."""
        data = pr if pr is not None else self.get_pr()
        if data.get("mergeable") is not True:
            return False
        return data.get("mergeable_state") != "dirty"

    def get_commit_status(self, head_sha: str) -> dict[str, Any]:
        """Combined legacy commit statuses (CLA Assistant / build live here)."""
        sha = normalize_sha(head_sha)
        cached = self._commit_status_cache.get(sha)
        if cached is not None:
            return cached

        response = self._http.get(f"/repos/{self._owner}/{self._repo}/commits/{sha}/status")
        response.raise_for_status()
        payload = response.json()
        self._commit_status_cache[sha] = payload
        return payload

    @staticmethod
    def _commit_status_is_cla(context: str) -> bool:
        return context in CLA_CHECK_NAMES

    @staticmethod
    def _commit_status_is_green(status: dict[str, Any]) -> bool:
        return status.get("state") == "success"

    def _head_sha(self, pr: Optional[dict[str, Any]] = None) -> str:
        data = pr if pr is not None else self.get_pr()
        head = data.get("head") or {}
        sha = head.get("sha")
        if not sha:
            raise ValueError(f"missing head.sha on PR {self._owner}/{self._repo}#{self._pr_number}")
        return normalize_sha(str(sha))

    def is_cla_passed(self, pr: Optional[dict[str, Any]] = None) -> bool:
        """True when CLA Assistant (commit status) is success."""
        head_sha = self._head_sha(pr)
        commit_status = self.get_commit_status(head_sha)
        for item in commit_status.get("statuses") or []:
            context = str(item.get("context") or "")
            if not self._commit_status_is_cla(context):
                continue
            if self._commit_status_is_green(item):
                return True
        return False

    def has_unsuccessful_cla_status(self, pr: Optional[dict[str, Any]] = None) -> bool:
        """True when a CLA commit status exists and none of them is success."""
        head_sha = self._head_sha(pr)
        commit_status = self.get_commit_status(head_sha)
        found_cla = False
        for item in commit_status.get("statuses") or []:
            context = str(item.get("context") or "")
            if not self._commit_status_is_cla(context):
                continue
            found_cla = True
            if self._commit_status_is_green(item):
                return False
        return found_cla

    def has_missing_cla_status(self, pr: Optional[dict[str, Any]] = None) -> bool:
        """True when no CLA Assistant commit status exists for the head SHA."""
        head_sha = self._head_sha(pr)
        commit_status = self.get_commit_status(head_sha)
        for item in commit_status.get("statuses") or []:
            context = str(item.get("context") or "")
            if self._commit_status_is_cla(context):
                return False
        return True

    def are_all_checks_green(
        self,
        pr: Optional[dict[str, Any]] = None,
        *,
        ignore_cla_statuses: bool = False,
    ) -> bool:
        """True when combined commit status is success (or no statuses yet)."""
        head_sha = self._head_sha(pr)
        commit_status = self.get_commit_status(head_sha)
        statuses = commit_status.get("statuses") or []
        if ignore_cla_statuses:
            statuses = [
                item
                for item in statuses
                if not self._commit_status_is_cla(str(item.get("context") or ""))
            ]
            return all(self._commit_status_is_green(item) for item in statuses)
        if not statuses:
            return True
        return commit_status.get("state") == "success"

    def is_pr_open(self, pr: Optional[dict[str, Any]] = None) -> bool:
        data = pr if pr is not None else self.get_pr()
        return data.get("state") == "open"

    def is_ready_for_mirror(self, pr: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        data = pr if pr is not None else self.get_pr()

        if not self._skip_checks_gate:
            if data.get("mergeable") is None:
                return {"ready": False, "reason": "mergeable_unknown"}

            if data.get("mergeable") is False:
                return {"ready": False, "reason": "not_mergeable"}

            if data.get("mergeable_state") == "dirty":
                return {"ready": False, "reason": "mergeable_state_dirty"}

        if not self._skip_cla_check and not self.is_cla_passed(data):
            return {"ready": False, "reason": "cla_not_signed"}

        if not self._skip_checks_gate and not self.are_all_checks_green(
            data,
            ignore_cla_statuses=self._skip_cla_check,
        ):
            return {"ready": False, "reason": "checks_not_green"}

        return {"ready": True, "reason": "ready"}
