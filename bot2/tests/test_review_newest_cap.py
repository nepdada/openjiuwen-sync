"""Review submission sync should only process the newest N GitHub reviews."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.models.reverse import GitHubPRReview
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.review_submission import (
    ReviewSubmissionSync,
    select_newest_github_reviews,
)
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService


def test_select_newest_github_reviews_orders_by_submitted_at() -> None:
    reviews = [
        GitHubPRReview(1, "old", "a", submitted_at="2026-01-01T00:00:00Z", state="APPROVED"),
        GitHubPRReview(3, "new", "a", submitted_at="2026-01-03T00:00:00Z", state="APPROVED"),
        GitHubPRReview(2, "mid", "a", submitted_at="2026-01-02T00:00:00Z", state="APPROVED"),
    ]
    assert [r.review_id for r in select_newest_github_reviews(reviews, 2)] == [3, 2]


def test_sync_reviews_respects_max_reviews_per_pr(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    github = MagicMock()
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-new")
    writeback = GitCodeWritebackService(client)
    sync = ReviewSubmissionSync(
        store, github, writeback, max_reviews_per_pr=2
    )

    results = sync.sync_reviews(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        reviews=[
            GitHubPRReview(
                1, "old", "alice", submitted_at="2026-01-01T00:00:00Z", state="APPROVED"
            ),
            GitHubPRReview(
                2, "mid", "alice", submitted_at="2026-01-02T00:00:00Z", state="APPROVED"
            ),
            GitHubPRReview(
                3, "new", "alice", submitted_at="2026-01-03T00:00:00Z", state="APPROVED"
            ),
        ],
    )
    written_ids = {r.github_comment_id for r in results if not r.skipped}
    assert written_ids == {2, 3}
    assert client.pulls.create_comment.call_count == 2


def test_list_reviews_skips_detail_fetch_for_dropped_reviews() -> None:
    github = MagicMock()
    github.list_reviews.return_value = [
        {
            "id": 1,
            "body": "old",
            "user": {"login": "alice", "type": "User"},
            "state": "APPROVED",
            "submitted_at": "2026-01-01T00:00:00Z",
        },
        {
            "id": 2,
            "body": "new",
            "user": {"login": "alice", "type": "User"},
            "state": "APPROVED",
            "submitted_at": "2026-01-02T00:00:00Z",
        },
        {
            "id": 3,
            "body": "newest",
            "user": {"login": "alice", "type": "User"},
            "state": "APPROVED",
            "submitted_at": "2026-01-03T00:00:00Z",
        },
    ]
    github.list_review_comments_for_review.return_value = []
    sync = ReviewSubmissionSync(
        MagicMock(), github, MagicMock(), max_reviews_per_pr=2
    )

    reviews = sync.list_reviews("acme/demo", 1)
    assert [r.review_id for r in reviews] == [3, 2]
    called_ids = [
        call.args[2] for call in github.list_review_comments_for_review.call_args_list
    ]
    assert called_ids == [3, 2]
