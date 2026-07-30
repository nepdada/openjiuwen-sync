from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.scanner.github_comment_scanner import (
    filter_github_comments,
    order_parents_before_children,
    should_sync_github_comment,
)


def test_filter_skips_bots_markers_and_synced() -> None:
    comments = [
        GitHubPRComment(comment_id=1, body="ok", author="alice"),
        GitHubPRComment(comment_id=2, body="ok", author="dependabot[bot]"),
        GitHubPRComment(
            comment_id=3,
            body="<!-- bot2-ci-writeback -->\nci",
            author="alice",
        ),
        GitHubPRComment(comment_id=4, body="ok", author="alice"),
        GitHubPRComment(comment_id=5, body="", author="alice"),
    ]
    selected = filter_github_comments(comments, synced_ids={"4"})
    assert [c.comment_id for c in selected] == [1]


def test_extra_bot_logins() -> None:
    comment = GitHubPRComment(comment_id=1, body="x", author="mirror-bot")
    ok, reason = should_sync_github_comment(
        comment,
        synced_ids=set(),
        extra_bot_logins=frozenset({"mirror-bot"}),
    )
    assert ok is False
    assert reason == "bot_author"


def test_skips_claassistant_by_default() -> None:
    comment = GitHubPRComment(
        comment_id=9,
        body="All commit authors signed the CLA.",
        author="CLAassistant",
    )
    ok, reason = should_sync_github_comment(comment, synced_ids=set())
    assert ok is False
    assert reason == "bot_author"


def test_allows_copilot_review_comment_author() -> None:
    comment = GitHubPRComment(
        comment_id=11,
        body="Consider extracting this helper.",
        author="Copilot",
        author_type="Bot",
        is_review=True,
        path="src/a.py",
        line=10,
    )
    ok, reason = should_sync_github_comment(comment, synced_ids=set())
    assert ok is True
    assert reason == "ok"


def test_allows_copilot_pull_request_reviewer_bot() -> None:
    comment = GitHubPRComment(
        comment_id=12,
        body="Nit: naming.",
        author="copilot-pull-request-reviewer[bot]",
        author_type="Bot",
        is_review=True,
    )
    ok, reason = should_sync_github_comment(comment, synced_ids=set())
    assert ok is True
    assert reason == "ok"


def test_still_skips_other_bots() -> None:
    comment = GitHubPRComment(
        comment_id=13,
        body="deps bump",
        author="dependabot[bot]",
        author_type="Bot",
    )
    ok, reason = should_sync_github_comment(comment, synced_ids=set())
    assert ok is False
    assert reason == "bot_author"


def test_skips_bot1_cla_guidance_marker() -> None:
    comment = GitHubPRComment(
        comment_id=10,
        body=(
            "Hi @octocat, thanks for your contribution!\n\n"
            "This pull request is currently waiting for the CLA Assistant check...\n\n"
            "<!-- bot1-cla-guidance -->"
        ),
        author="mirror-bot",
        author_type="User",
    )
    ok, reason = should_sync_github_comment(comment, synced_ids=set())
    assert ok is False
    assert reason == "loop_marker:bot1-cla-guidance"


def test_order_parents_before_children() -> None:
    child = GitHubPRComment(comment_id=2, body="child", author="b", in_reply_to=1)
    parent = GitHubPRComment(comment_id=1, body="parent", author="a")
    other = GitHubPRComment(comment_id=3, body="other", author="c")
    ordered = order_parents_before_children([child, other, parent])
    assert [c.comment_id for c in ordered] == [1, 2, 3]
