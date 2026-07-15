"""Cleanup mirror PR and branch after GitCode merge or GitHub PR close."""

from __future__ import annotations

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log

MIRROR_BRANCH_PREFIX = "github-pr-"


class MirrorCleanupService:
    def __init__(
        self,
        client: GitCode,
        target: MirrorTarget,
        *,
        branch_client: GitCode | None = None,
    ) -> None:
        self._client = client
        self._branch_client = branch_client or client
        self._target = target

    def cleanup(
        self,
        *,
        gitcode_pr_number: int,
        github_pr: int,
        source_branch: str,
        close_pr: bool = True,
    ) -> bool:
        closed = self._close_pr(gitcode_pr_number) if close_pr else True
        deleted = self._delete_mirror_branches(source_branch=source_branch, github_pr=github_pr)
        ok = closed and deleted
        log(
            "bot2",
            f"cleanup mirror PR #{gitcode_pr_number} github_pr={github_pr} "
            f"branch={source_branch} closed={closed} deleted={deleted}",
        )
        return ok

    def _close_pr(self, pr_number: int) -> bool:
        try:
            self._client.pulls.update(
                number=pr_number,
                owner=self._target.gitcode_owner,
                repo=self._target.gitcode_repo,
                state="closed",
            )
            return True
        except GitCodeAPIError as exc:
            if exc.status_code == 404:
                return True
            if exc.status_code == 400 and _is_already_terminal_close_error(exc):
                log(
                    "bot2",
                    f"gitcode PR #{pr_number} already closed/merged — skip close",
                )
                return True
            # Deferred cleanup: MR may already be closed/gone; GitCode sometimes
            # returns 403 instead of a terminal-state 400. Mark done so bot2 stops
            # re-scanning forever (bot1 already flipped status=cleaned).
            if _is_forbidden(exc):
                log(
                    "bot2",
                    f"gitcode PR #{pr_number} close forbidden — treat as cleaned: {exc}",
                )
                return True
            raise

    def _delete_mirror_branches(self, *, source_branch: str, github_pr: int) -> bool:
        candidates = _branch_delete_candidates(source_branch, github_pr)
        if not candidates:
            return True
        for branch in candidates:
            try:
                path = self._branch_client._repo_path(  # noqa: SLF001
                    "branches",
                    branch,
                    owner=self._target.branch_repo_owner,
                    repo=self._target.branch_repo_name,
                )
                self._branch_client.request("DELETE", path)
                return True
            except Exception as exc:
                if _is_branch_not_found(exc) or _is_forbidden(exc):
                    if _is_forbidden(exc):
                        log(
                            "bot2",
                            f"delete branch {self._target.branch_full_name}:{branch} "
                            f"forbidden — treat as already gone: {exc}",
                        )
                    continue
                raise
        return True


def _branch_delete_candidates(source_branch: str, github_pr: int) -> list[str]:
    candidates: list[str] = []
    for raw in (source_branch, f"{MIRROR_BRANCH_PREFIX}{github_pr}"):
        name = (raw or "").strip()
        if name and name not in candidates:
            candidates.append(name)
    return candidates


def _is_branch_not_found(exc: Exception) -> bool:
    if isinstance(exc, GitCodeAPIError) and exc.status_code in {404, 405, 422}:
        return True
    text = str(exc).lower()
    return "404" in text and ("branch or tag not found" in text or "not found" in text)


def _is_forbidden(exc: Exception) -> bool:
    if isinstance(exc, GitCodeAPIError) and exc.status_code == 403:
        return True
    text = str(exc).lower()
    return "403" in text and ("forbidden" in text or "unauthorized" in text)


def _is_already_terminal_close_error(exc: GitCodeAPIError) -> bool:
    message = str(exc).lower()
    markers = (
        "cannot be closed",
        "not in opened",
        "not in open",
        "already merged",
        "already closed",
    )
    return any(marker in message for marker in markers)
