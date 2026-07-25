"""Orchestrate GitHub → GitCode comment reverse sync for one mirror PR."""

from __future__ import annotations

from typing import Optional, Sequence

from bot2_ci_writeback.models.ci_state import MirrorPRSnapshot
from bot2_ci_writeback.models.reverse import GitHubPRComment, ReverseWritebackResult
from bot2_ci_writeback.models.writeback import ProcessOutcome
from bot2_ci_writeback.scanner.github_comment_scanner import (
    order_parents_before_children,
    parse_issue_comment_payload,
    parse_review_comment_payload,
    should_sync_github_comment,
)
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.issue_links import Bot1PrIndex, Bot3IssueIndex, Bot4MetaPrResolver, Bot4PrIndex
from bot2_ci_writeback.sync.review_submission import ReviewSubmissionSync
from bot2_ci_writeback.writeback.gitcode_writeback import (
    GitCodeWritebackService,
    ParentContext,
)
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from shared.logging.console import log


def select_newest_github_comments(
    comments: Sequence[GitHubPRComment],
    limit: int,
) -> list[GitHubPRComment]:
    """Return the newest ``limit`` comments by ``created_at`` (then id)."""
    if limit <= 0 or len(comments) <= limit:
        return list(comments)
    ordered = sorted(
        comments,
        key=lambda item: (item.created_at or "", item.comment_id),
        reverse=True,
    )
    return ordered[:limit]


class ReverseCommentSync:
    def __init__(
        self,
        store: StateStore,
        github: GitHubWritebackClient,
        gitcode_writeback: GitCodeWritebackService,
        *,
        extra_bot_logins: frozenset[str] = frozenset(),
        issue_index: Optional[Bot3IssueIndex] = None,
        pr_index: Optional[Bot1PrIndex] = None,
        bot4_pr_index: Optional[Bot4PrIndex] = None,
        bot4_meta_resolver: Optional[Bot4MetaPrResolver] = None,
        max_comments_per_pr: int = 0,
    ) -> None:
        self._store = store
        self._github = github
        self._writeback = gitcode_writeback
        self._extra_bot_logins = extra_bot_logins
        self._issue_index = issue_index
        self._pr_index = pr_index
        self._bot4_pr_index = bot4_pr_index
        self._bot4_meta_resolver = bot4_meta_resolver
        self._max_comments_per_pr = max(0, int(max_comments_per_pr))

    def list_comments(self, github_repo: str, github_pr: int) -> list[GitHubPRComment]:
        newest_limit = self._max_comments_per_pr
        comments: list[GitHubPRComment] = []
        for raw in self._github.list_issue_comments(
            github_repo, github_pr, newest_limit=newest_limit
        ):
            parsed = parse_issue_comment_payload(raw)
            if parsed is not None:
                comments.append(parsed)
        for raw in self._github.list_review_comments(
            github_repo, github_pr, newest_limit=newest_limit
        ):
            parsed = parse_review_comment_payload(raw)
            if parsed is not None:
                comments.append(parsed)
        capped = select_newest_github_comments(comments, newest_limit)
        if newest_limit > 0 and len(comments) > len(capped):
            log(
                "bot2",
                f"reverse {github_repo}#{github_pr}: capped to newest "
                f"{len(capped)}/{len(comments)} github comment(s)",
            )
        return capped

    def _parent_context(
        self,
        sync_key: str,
        comment: GitHubPRComment,
        by_id: dict[int, GitHubPRComment],
    ) -> ParentContext:
        if comment.in_reply_to is None:
            return ParentContext()
        parent_github_id = comment.in_reply_to
        gitcode_id = self._store.find_gitcode_id_for_github_comment(sync_key, parent_github_id)
        parent = by_id.get(parent_github_id)
        return ParentContext(
            gitcode_comment_id=gitcode_id,
            author=(parent.author if parent else "unknown"),
            summary=(
                parent.body
                if parent
                else f"GitHub comment #{parent_github_id}"
            ),
        )

    def sync_comments(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_repo: str,
        github_pr: int,
        comments: Optional[list[GitHubPRComment]] = None,
    ) -> list[ReverseWritebackResult]:
        all_comments = comments if comments is not None else self.list_comments(
            github_repo, github_pr
        )
        if comments is not None and self._max_comments_per_pr > 0:
            all_comments = select_newest_github_comments(
                all_comments, self._max_comments_per_pr
            )
        by_id = {item.comment_id: item for item in all_comments}
        ordered = order_parents_before_children(all_comments)
        results: list[ReverseWritebackResult] = []
        for comment in ordered:
            ok, reason = should_sync_github_comment(
                comment,
                synced_ids=self._store.get_synced_github_comment_ids(sync_key),
                extra_bot_logins=self._extra_bot_logins,
            )
            if not ok:
                results.append(
                    ReverseWritebackResult(
                        github_comment_id=comment.comment_id,
                        gitcode_comment_id="",
                        comment_kind="",
                        skipped=True,
                        reason=reason,
                    )
                )
                continue
            parent = self._parent_context(sync_key, comment, by_id)
            try:
                result = self._writeback.write_comment(
                    gitcode_owner=gitcode_owner,
                    gitcode_repo=gitcode_repo,
                    gitcode_pr=gitcode_pr,
                    comment=comment,
                    parent=parent,
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"reverse sync failed {github_repo}#{github_pr} "
                    f"comment={comment.comment_id}: {exc}",
                )
                results.append(
                    ReverseWritebackResult(
                        github_comment_id=comment.comment_id,
                        gitcode_comment_id="",
                        comment_kind="",
                        skipped=True,
                        reason=f"error:{exc}",
                    )
                )
                continue
            self._store.mark_gitcode_comment_from_github(
                sync_key,
                comment.comment_id,
                result.gitcode_comment_id,
                kind=result.comment_kind,
            )
            if result.gitcode_comment_id and not result.skipped:
                from datetime import datetime, timezone

                from bot2_ci_writeback.sync.comment_hash import hash_comment_body
                from bot2_ci_writeback.writeback.github_comment_format import (
                    format_github_to_gitcode_comment,
                )

                outbound = format_github_to_gitcode_comment(
                    author=comment.author,
                    body=comment.body,
                    github_repo=github_repo,
                    issue_index=self._issue_index,
                    pr_index=self._pr_index,
                    bot4_pr_index=self._bot4_pr_index,
                    bot4_meta_resolver=self._bot4_meta_resolver,
                )
                self._store.set_comment_sync_meta(
                    sync_key,
                    gitcode_comment_id=str(result.gitcode_comment_id),
                    github_comment_id=comment.comment_id,
                    body_hash=hash_comment_body(outbound),
                    last_write_source="github",
                    last_write_at=datetime.now(timezone.utc).isoformat(),
                    kind=result.comment_kind or "issue",
                )
            results.append(result)
            log(
                "bot2",
                f"reverse synced github_comment={comment.comment_id} -> "
                f"gitcode_comment={result.gitcode_comment_id} "
                f"kind={result.comment_kind} fallback={result.used_reply_fallback}",
            )
        return results

    def sync_snapshot(self, snapshot: MirrorPRSnapshot) -> list[ProcessOutcome]:
        meta = snapshot.metadata
        if not snapshot.github_pr_open:
            return [
                ProcessOutcome(
                    github_repo=meta.github_repo,
                    github_pr=meta.github_pr,
                    head_sha=meta.head_sha,
                    gitcode_pr_number=snapshot.gitcode_pr_number,
                    ci_status="",
                    skipped=True,
                    reason="github_pr_closed_skip_reverse",
                )
            ]
        sync_key = StateStore.gitcode_pr_key(
            snapshot.gitcode_owner,
            snapshot.gitcode_repo,
            snapshot.gitcode_pr_number,
        )
        results = self.sync_comments(
            sync_key=sync_key,
            gitcode_owner=snapshot.gitcode_owner,
            gitcode_repo=snapshot.gitcode_repo,
            gitcode_pr=snapshot.gitcode_pr_number,
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
        )
        review_sync = ReviewSubmissionSync(
            self._store,
            self._github,
            self._writeback,
            extra_bot_logins=self._extra_bot_logins,
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
            max_reviews_per_pr=self._max_comments_per_pr,
        )
        results.extend(
            review_sync.sync_reviews(
                sync_key=sync_key,
                gitcode_owner=snapshot.gitcode_owner,
                gitcode_repo=snapshot.gitcode_repo,
                gitcode_pr=snapshot.gitcode_pr_number,
                github_repo=meta.github_repo,
                github_pr=meta.github_pr,
            )
        )
        outcomes: list[ProcessOutcome] = []
        for result in results:
            if result.skipped:
                if result.reason == "already_synced":
                    continue
                outcomes.append(
                    ProcessOutcome(
                        github_repo=meta.github_repo,
                        github_pr=meta.github_pr,
                        head_sha=meta.head_sha,
                        gitcode_pr_number=snapshot.gitcode_pr_number,
                        ci_status="",
                        skipped=True,
                        reason=f"reverse:{result.reason}",
                    )
                )
                continue
            outcomes.append(
                ProcessOutcome(
                    github_repo=meta.github_repo,
                    github_pr=meta.github_pr,
                    head_sha=meta.head_sha,
                    gitcode_pr_number=snapshot.gitcode_pr_number,
                    ci_status="",
                    writeback_ok=True,
                    reason=(
                        (
                            "reverse_review_submission"
                            if result.comment_kind == "review_submission"
                            else "reverse_synced"
                        )
                        + ("_reply_fallback" if result.used_reply_fallback else "")
                    ),
                )
            )
        if not outcomes:
            outcomes.append(
                ProcessOutcome(
                    github_repo=meta.github_repo,
                    github_pr=meta.github_pr,
                    head_sha=meta.head_sha,
                    gitcode_pr_number=snapshot.gitcode_pr_number,
                    ci_status="",
                    skipped=True,
                    reason="reverse_no_new_github_comments",
                )
            )
        return outcomes
