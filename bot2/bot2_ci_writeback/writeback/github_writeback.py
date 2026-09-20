"""Apply CI results to GitHub PRs."""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

import httpx

from bot2_ci_writeback.models.ci_state import CIStatus, status_from_label
from bot2_ci_writeback.models.writeback import WritebackPayload, WritebackResult
from bot2_ci_writeback.sync.issue_links import (
    Bot1PrIndex,
    Bot3IssueIndex,
    Bot4MetaPrResolver,
    Bot4PrIndex,
    format_github_forward_comment,
)
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from bot2_ci_writeback.writeback.review_anchor import (
    is_unresolved_line_error,
    nearest_commentable_line,
)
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
        issue_index: Optional[Bot3IssueIndex] = None,
        pr_index: Optional[Bot1PrIndex] = None,
        bot4_pr_index: Optional[Bot4PrIndex] = None,
        bot4_meta_resolver: Optional[Bot4MetaPrResolver] = None,
    ) -> None:
        self._client = client
        self._enable_check_run = enable_check_run
        self._retry_attempts = retry_attempts
        self._issue_index = issue_index
        self._pr_index = pr_index
        self._bot4_pr_index = bot4_pr_index
        self._bot4_meta_resolver = bot4_meta_resolver

    def sync_labels(
        self,
        payload: WritebackPayload,
        *,
        stale: bool,
    ) -> list[str]:
        if stale or payload.status == CIStatus.UNKNOWN:
            return []

        # Terminal statuses are mutually exclusive on GitHub (and drop ci-running).
        # Running clears both terminals so a re-triggered pipeline shows in progress.
        if payload.status == CIStatus.RUNNING:
            for obsolete in (CIStatus.SUCCESSFUL, CIStatus.FAILED):
                self._client.remove_label(
                    payload.github_repo,
                    payload.github_pr,
                    obsolete.value,
                )
            return self._client.add_labels(
                payload.github_repo,
                payload.github_pr,
                [CIStatus.RUNNING.value],
            )

        if not payload.status.is_terminal:
            return []

        opposite = (
            CIStatus.FAILED
            if payload.status == CIStatus.SUCCESSFUL
            else CIStatus.SUCCESSFUL
        )
        desired = [
            label
            for label in (list(payload.labels) or [payload.status.value])
            if label not in {CIStatus.RUNNING.value, opposite.value}
        ]
        if payload.status.value not in desired:
            desired.append(payload.status.value)

        for obsolete in (CIStatus.RUNNING, opposite):
            self._client.remove_label(
                payload.github_repo,
                payload.github_pr,
                obsolete.value,
            )
        return self._client.add_labels(payload.github_repo, payload.github_pr, desired)

    def align_labels(
        self,
        *,
        github_repo: str,
        github_pr: int,
        desired: tuple[str, ...],
        excluded: frozenset[str] = frozenset(),
    ) -> list[str]:
        """Make GitHub PR labels match the GitCode label set exactly.

        Adds every desired label missing on GitHub and removes GitHub labels
        that GitCode no longer has. Labels in ``excluded`` are never added and
        never removed (e.g. CLA gate state is GitCode-only). CI terminal
        labels keep their mutual exclusion: the resolved status (terminal
        beats running) is the only CI label kept even if GitCode still
        carries several.
        """
        desired = tuple(dict.fromkeys(label.strip() for label in desired if label.strip()))

        # Terminal exclusivity: mirror only the resolved CI status label.
        ci_found = [
            status_from_label(label)
            for label in desired
            if status_from_label(label) is not None
        ]
        if ci_found:
            resolved = CIStatus.RUNNING
            for terminal in (CIStatus.SUCCESSFUL, CIStatus.FAILED):
                if terminal in ci_found:
                    resolved = terminal
                    break
            keep = resolved.value
            desired = (
                *(label for label in desired if status_from_label(label) is None),
                keep,
            )

        desired_set = set(desired)
        existing = self._client.list_labels(github_repo, github_pr)
        for label in existing:
            if label not in desired_set and label not in excluded:
                self._client.remove_label(github_repo, github_pr, label)

        existing_set = set(existing)
        to_add = [label for label in desired if label not in existing_set]
        if not to_add:
            return []
        return self._client.add_labels(github_repo, github_pr, to_add)

    def _remap_review_line(self, payload: WritebackPayload) -> Optional[int]:
        if not payload.review_path or payload.review_line <= 0:
            return None
        patch = self._client.get_pull_file_patch(
            payload.github_repo,
            payload.github_pr,
            payload.review_path,
        )
        if not patch:
            return None
        return nearest_commentable_line(
            patch,
            payload.review_line,
            side=payload.review_side or "RIGHT",
        )

    def _create_review_comment(self, payload: WritebackPayload, comment_body: str) -> int:
        commit_id = payload.head_sha
        side = payload.review_side or "RIGHT"
        if payload.in_reply_to is not None:
            return self._client.create_pull_review_comment(
                payload.github_repo,
                payload.github_pr,
                comment_body,
                commit_id=commit_id,
                path=payload.review_path,
                line=payload.review_line,
                start_line=payload.review_start_line,
                in_reply_to=payload.in_reply_to,
                side=side,
            )
        if not payload.review_path or payload.review_line <= 0:
            raise ValueError("review comment requires review_path and review_line")
        return self._client.create_pull_review_comment(
            payload.github_repo,
            payload.github_pr,
            comment_body,
            commit_id=commit_id,
            path=payload.review_path,
            line=payload.review_line,
            start_line=payload.review_start_line,
            side=side,
        )

    def _post_comment(self, payload: WritebackPayload, comment_body: str) -> tuple[int, str, bool]:
        if not payload.use_review_comment:
            comment_id = self._client.create_pr_comment(
                payload.github_repo,
                payload.github_pr,
                comment_body,
                in_reply_to=payload.in_reply_to,
            )
            return comment_id, "issue", False

        try:
            comment_id = self._create_review_comment(payload, comment_body)
            return comment_id, "review", False
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 422:
                raise
            remapped_line: Optional[int] = None
            if payload.in_reply_to is None and is_unresolved_line_error(exc):
                remapped_line = self._remap_review_line(payload)
                if remapped_line is not None and remapped_line != payload.review_line:
                    remapped = replace(payload, review_line=remapped_line)
                    try:
                        comment_id = self._create_review_comment(remapped, comment_body)
                        log(
                            "bot2",
                            f"review comment remapped {payload.github_repo}#{payload.github_pr} "
                            f"path={payload.review_path!r} "
                            f"line {payload.review_line}->{remapped_line} "
                            f"side={payload.review_side} gc_comment={payload.gitcode_comment_id}",
                        )
                        return comment_id, "review", False
                    except httpx.HTTPStatusError as retry_exc:
                        if retry_exc.response.status_code != 422:
                            raise
                        exc = retry_exc
            log(
                "bot2",
                f"review comment rejected {payload.github_repo}#{payload.github_pr} "
                f"path={payload.review_path!r} line={payload.review_line} side={payload.review_side} "
                f"remapped_line={remapped_line} "
                f"gc_comment={payload.gitcode_comment_id} — falling back to issue comment",
            )
            comment_id = self._client.create_pr_comment(
                payload.github_repo,
                payload.github_pr,
                comment_body,
                in_reply_to=payload.in_reply_to,
            )
            return comment_id, "issue", True

    def writeback(self, payload: WritebackPayload) -> WritebackResult:
        def _do_writeback() -> WritebackResult:
            if not payload.comment_body.strip():
                raise ValueError("CI comment body is empty; refusing to write back")

            comment_body = format_github_forward_comment(
                head_sha=payload.head_sha,
                body=payload.comment_body,
                stale=payload.stale,
                github_repo=payload.github_repo,
                issue_index=self._issue_index,
                pr_index=self._pr_index,
                bot4_pr_index=self._bot4_pr_index,
                bot4_meta_resolver=self._bot4_meta_resolver,
            )
            comment_id, comment_kind, review_fallback = self._post_comment(payload, comment_body)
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
                f"kind={comment_kind} "
                f"review_fallback={review_fallback} "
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
                review_comment_fallback=review_fallback,
                labels_applied=applied,
                check_run_id=check_run_id,
            )

        return retry_call(
            _do_writeback,
            max_attempts=self._retry_attempts,
            should_retry=is_transient_github_error,
        )
