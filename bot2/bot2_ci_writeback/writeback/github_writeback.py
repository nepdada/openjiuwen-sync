"""Apply CI results to GitHub PRs."""

from __future__ import annotations

from typing import Optional

from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload, WritebackResult
from bot2_ci_writeback.writeback.comment import format_writeback_comment
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from shared.logging.console import log
from shared.retry import is_transient_github_error, retry_call


DEFAULT_CHECK_NAME = "CodeArts CI"


def _check_run_fields(status: CIStatus) -> tuple[str, Optional[str]]:
    if status == CIStatus.RUNNING:
        return "in_progress", None
    if status == CIStatus.SUCCESSFUL:
        return "completed", "success"
    if status == CIStatus.FAILED:
        return "completed", "failure"
    return "completed", "neutral"


class GitHubWritebackService:
    def __init__(
        self,
        client: GitHubWritebackClient,
        *,
        enable_check_run: bool = False,
        retry_attempts: int = 3,
    ) -> None:
        self._client = client
        self._enable_check_run = enable_check_run
        self._retry_attempts = retry_attempts

    def sync_labels(
        self,
        payload: WritebackPayload,
        *,
        stale: bool,
    ) -> list[str]:
        if stale or payload.status == CIStatus.UNKNOWN:
            return []
        labels = list(payload.labels) or [payload.status.value]
        if not payload.status.is_terminal:
            return []
        self._client.remove_label(
            payload.github_repo,
            payload.github_pr,
            CIStatus.RUNNING.value,
        )
        return self._client.add_labels(payload.github_repo, payload.github_pr, labels)

    def writeback(self, payload: WritebackPayload) -> WritebackResult:
        def _do_writeback() -> WritebackResult:
            if not payload.comment_body.strip():
                raise ValueError("CI comment body is empty; refusing to write back")

            comment_body = format_writeback_comment(
                head_sha=payload.head_sha,
                body=payload.comment_body,
                stale=payload.stale,
                gitcode_author=payload.gitcode_author,
                gitcode_author_id=payload.gitcode_author_id,
                gitcode_created_at=payload.gitcode_created_at,
            )
            if payload.use_review_comment:
                commit_id = payload.review_commit_sha or payload.head_sha
                if payload.in_reply_to is not None:
                    comment_id = self._client.create_pull_review_comment(
                        payload.github_repo,
                        payload.github_pr,
                        comment_body,
                        commit_id=commit_id,
                        path=payload.review_path,
                        line=payload.review_line,
                        start_line=payload.review_start_line,
                        in_reply_to=payload.in_reply_to,
                    )
                else:
                    if not payload.review_path or payload.review_line <= 0:
                        raise ValueError(
                            "review comment requires review_path and review_line"
                        )
                    comment_id = self._client.create_pull_review_comment(
                        payload.github_repo,
                        payload.github_pr,
                        comment_body,
                        commit_id=commit_id,
                        path=payload.review_path,
                        line=payload.review_line,
                        start_line=payload.review_start_line,
                    )
                comment_kind = "review"
            else:
                comment_id = self._client.create_pr_comment(
                    payload.github_repo,
                    payload.github_pr,
                    comment_body,
                    in_reply_to=payload.in_reply_to,
                )
                comment_kind = "issue"
            applied = self.sync_labels(payload, stale=payload.stale)

            check_run_id: Optional[int] = None
            if self._enable_check_run or payload.check_run:
                check_name = DEFAULT_CHECK_NAME
                summary = payload.comment_body or payload.status.value
                if payload.check_run:
                    check_name = str(payload.check_run.get("name") or check_name)
                    summary = str(payload.check_run.get("summary") or summary)
                run_status, conclusion = _check_run_fields(payload.status)
                check_run_id = self._client.create_check_run(
                    payload.github_repo,
                    name=check_name,
                    head_sha=payload.head_sha,
                    status=run_status,
                    conclusion=conclusion,
                    output_title=f"CodeArts CI {payload.status.value}",
                    output_summary=summary,
                )

            log(
                "bot2",
                f"writeback ok {payload.github_repo}#{payload.github_pr} "
                f"head_sha={payload.head_sha} gc_comment={payload.gitcode_comment_id} "
                f"kind={'review' if payload.use_review_comment else 'issue'} "
                f"in_reply_to={payload.in_reply_to} "
                f"status={payload.status.value} stale={payload.stale}",
            )
            return WritebackResult(
                github_repo=payload.github_repo,
                github_pr=payload.github_pr,
                head_sha=payload.head_sha,
                status=payload.status,
                comment_id=comment_id,
                comment_kind=comment_kind,
                labels_applied=applied,
                check_run_id=check_run_id,
            )

        return retry_call(
            _do_writeback,
            max_attempts=self._retry_attempts,
            should_retry=is_transient_github_error,
        )
