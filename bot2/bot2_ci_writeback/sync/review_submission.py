"""Sync GitHub PR review submissions → GitCode conversation notes."""

from __future__ import annotations

from typing import Optional

from bot2_ci_writeback.models.reverse import (
    GitHubPRReview,
    GitHubReviewLocation,
    ReverseWritebackResult,
)
from bot2_ci_writeback.scanner.github_comment_scanner import is_github_bot_author
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.issue_links import Bot1PrIndex, Bot3IssueIndex, Bot4MetaPrResolver, Bot4PrIndex
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from bot2_ci_writeback.writeback.github_comment_format import format_github_review_submission
from shared.logging.console import log

_SKIP_STATES = frozenset({"PENDING", ""})


def parse_review_payload(
    raw: dict,
    *,
    locations: tuple[GitHubReviewLocation, ...] = (),
) -> Optional[GitHubPRReview]:
    try:
        review_id = int(raw.get("id"))
    except (TypeError, ValueError):
        return None
    user = raw.get("user") or {}
    state = str(raw.get("state") or "COMMENTED").strip().upper()
    return GitHubPRReview(
        review_id=review_id,
        body=str(raw.get("body") or ""),
        author=str(user.get("login") or ""),
        author_type=str(user.get("type") or "User"),
        state=state,
        commit_id=str(raw.get("commit_id") or ""),
        submitted_at=str(raw.get("submitted_at") or ""),
        locations=locations,
    )


def locations_from_review_comments(raw_comments: list[dict]) -> tuple[GitHubReviewLocation, ...]:
    locs: list[GitHubReviewLocation] = []
    seen: set[tuple[str, int]] = set()
    for raw in raw_comments:
        if not isinstance(raw, dict):
            continue
        path = str(raw.get("path") or "").strip()
        if not path:
            continue
        line_raw = raw.get("line") or raw.get("original_line") or 0
        try:
            line = int(line_raw or 0)
        except (TypeError, ValueError):
            line = 0
        key = (path, line)
        if key in seen:
            continue
        seen.add(key)
        locs.append(GitHubReviewLocation(path=path, line=line))
    return tuple(locs)


def should_sync_github_review(
    review: GitHubPRReview,
    *,
    synced_ids: set[str],
    extra_bot_logins: frozenset[str] | set[str] = frozenset(),
) -> tuple[bool, str]:
    review_id = str(review.review_id)
    if review_id in synced_ids:
        return False, "already_synced"
    if review.state in _SKIP_STATES:
        return False, "pending_review"
    if is_github_bot_author(
        review.author,
        review.author_type,
        extra_bot_logins=extra_bot_logins,
    ):
        return False, "bot_author"
    has_body = bool((review.body or "").strip())
    notable_state = review.state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
    # COMMENTED with no review body is just the shell around line comments,
    # which are already reverse-synced individually — skip the empty summary.
    if review.state == "COMMENTED" and not has_body:
        return False, "empty_commented"
    if not has_body and not notable_state and not review.locations:
        return False, "empty_review"
    return True, "ok"


class ReviewSubmissionSync:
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
    ) -> None:
        self._store = store
        self._github = github
        self._writeback = gitcode_writeback
        self._extra_bot_logins = extra_bot_logins
        self._issue_index = issue_index
        self._pr_index = pr_index
        self._bot4_pr_index = bot4_pr_index
        self._bot4_meta_resolver = bot4_meta_resolver

    def list_reviews(self, github_repo: str, github_pr: int) -> list[GitHubPRReview]:
        reviews: list[GitHubPRReview] = []
        for raw in self._github.list_reviews(github_repo, github_pr):
            review_id = raw.get("id")
            locs: tuple[GitHubReviewLocation, ...] = ()
            try:
                rid = int(review_id)
            except (TypeError, ValueError):
                rid = 0
            if rid:
                try:
                    locs = locations_from_review_comments(
                        self._github.list_review_comments_for_review(
                            github_repo, github_pr, rid
                        )
                    )
                except Exception as exc:
                    log(
                        "bot2",
                        f"list review comments failed {github_repo}#{github_pr} "
                        f"review={rid}: {exc}",
                    )
            parsed = parse_review_payload(raw, locations=locs)
            if parsed is not None:
                reviews.append(parsed)
        return reviews

    def sync_reviews(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_repo: str,
        github_pr: int,
        reviews: Optional[list[GitHubPRReview]] = None,
    ) -> list[ReverseWritebackResult]:
        items = reviews if reviews is not None else self.list_reviews(github_repo, github_pr)
        synced = self._store.get_synced_github_review_ids(sync_key)
        results: list[ReverseWritebackResult] = []
        for review in items:
            ok, reason = should_sync_github_review(
                review,
                synced_ids=synced,
                extra_bot_logins=self._extra_bot_logins,
            )
            if not ok:
                results.append(
                    ReverseWritebackResult(
                        github_comment_id=review.review_id,
                        gitcode_comment_id="",
                        comment_kind="review_submission",
                        skipped=True,
                        reason=reason,
                    )
                )
                continue
            body = format_github_review_submission(
                author=review.author,
                state=review.state,
                body=review.body,
                locations=[(loc.path, loc.line) for loc in review.locations],
                github_repo=github_repo,
                issue_index=self._issue_index,
                pr_index=self._pr_index,
                bot4_pr_index=self._bot4_pr_index,
                bot4_meta_resolver=self._bot4_meta_resolver,
            )
            try:
                gitcode_id = self._writeback.post_conversation_comment(
                    gitcode_owner=gitcode_owner,
                    gitcode_repo=gitcode_repo,
                    gitcode_pr=gitcode_pr,
                    body=body,
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"review submission sync failed {github_repo}#{github_pr} "
                    f"review={review.review_id}: {exc}",
                )
                results.append(
                    ReverseWritebackResult(
                        github_comment_id=review.review_id,
                        gitcode_comment_id="",
                        comment_kind="review_submission",
                        skipped=True,
                        reason=f"error:{exc}",
                    )
                )
                continue
            self._store.mark_github_review_synced(sync_key, review.review_id, gitcode_id)
            synced.add(str(review.review_id))
            results.append(
                ReverseWritebackResult(
                    github_comment_id=review.review_id,
                    gitcode_comment_id=gitcode_id,
                    comment_kind="review_submission",
                )
            )
            log(
                "bot2",
                f"reverse synced github_review={review.review_id} -> "
                f"gitcode_comment={gitcode_id} state={review.state} "
                f"locations={len(review.locations)}",
            )
        return results
