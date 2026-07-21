from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.models.reverse import GitHubPRReview, GitHubReviewLocation
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.review_submission import (
    ReviewSubmissionSync,
    should_sync_github_review,
)
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from bot2_ci_writeback.writeback.github_comment_format import REVERSE_META_START


def test_should_skip_empty_commented_even_with_locations() -> None:
    """Line comments are synced separately; empty COMMENTED summaries are noise."""
    review = GitHubPRReview(
        review_id=1,
        body="",
        author="alice",
        state="COMMENTED",
        locations=(GitHubReviewLocation("a.py", 2),),
    )
    ok, reason = should_sync_github_review(review, synced_ids=set())
    assert ok is False
    assert reason == "empty_commented"


def test_should_skip_empty_commented_without_locations() -> None:
    review = GitHubPRReview(
        review_id=2,
        body="",
        author="alice",
        state="COMMENTED",
    )
    ok, reason = should_sync_github_review(review, synced_ids=set())
    assert ok is False
    assert reason == "empty_commented"


def test_should_sync_commented_with_body() -> None:
    review = GitHubPRReview(
        review_id=3,
        body="Ok",
        author="alice",
        state="COMMENTED",
        locations=(GitHubReviewLocation("a.py", 2),),
    )
    ok, reason = should_sync_github_review(review, synced_ids=set())
    assert ok is True
    assert reason == "ok"


def test_should_sync_approved_with_empty_body() -> None:
    review = GitHubPRReview(
        review_id=4,
        body="",
        author="alice",
        state="APPROVED",
    )
    ok, reason = should_sync_github_review(review, synced_ids=set())
    assert ok is True
    assert reason == "ok"


def test_sync_reviews_posts_summary_and_records_state(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    github = MagicMock()
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-review-1")
    writeback = GitCodeWritebackService(client)
    sync = ReviewSubmissionSync(store, github, writeback)

    results = sync.sync_reviews(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        reviews=[
            GitHubPRReview(
                review_id=4707478858,
                body="Ok",
                author="alice",
                state="COMMENTED",
                locations=(
                    GitHubReviewLocation("test_bot2_comment.txt", 1),
                    GitHubReviewLocation("test_github_0713.md", 2),
                ),
            )
        ],
    )
    written = [r for r in results if not r.skipped]
    assert len(written) == 1
    assert written[0].comment_kind == "review_submission"
    assert store.get_synced_github_review_ids(key) == {"4707478858"}
    body = client.pulls.create_comment.call_args.kwargs["body"]
    assert "@alice submitted a GitHub review:" in body
    assert "[@alice submitted a GitHub review]:" not in body
    assert "**State:** `COMMENTED`" in body
    assert "Ok" in body
    assert "- `test_bot2_comment.txt:1`" in body
    assert "- `test_github_0713.md:2`" in body
    assert REVERSE_META_START in body
