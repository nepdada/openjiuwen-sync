"""Reverse sync should only process the newest N GitHub comments."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.reverse import ReverseCommentSync, select_newest_github_comments
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService


def test_select_newest_github_comments_orders_by_created_at() -> None:
    comments = [
        GitHubPRComment(1, "old", "a", created_at="2026-01-01T00:00:00Z"),
        GitHubPRComment(3, "new", "a", created_at="2026-01-03T00:00:00Z"),
        GitHubPRComment(2, "mid", "a", created_at="2026-01-02T00:00:00Z"),
    ]
    assert [c.comment_id for c in select_newest_github_comments(comments, 2)] == [3, 2]


def test_reverse_sync_comments_respects_max_comments_per_pr(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    github = MagicMock()
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-new")
    writeback = GitCodeWritebackService(client)
    sync = ReverseCommentSync(
        store, github, writeback, max_comments_per_pr=2
    )

    results = sync.sync_comments(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        comments=[
            GitHubPRComment(1, "old", "alice", created_at="2026-01-01T00:00:00Z"),
            GitHubPRComment(2, "mid", "alice", created_at="2026-01-02T00:00:00Z"),
            GitHubPRComment(3, "new", "alice", created_at="2026-01-03T00:00:00Z"),
        ],
    )
    written_ids = {r.github_comment_id for r in results if not r.skipped}
    assert written_ids == {2, 3}
    assert client.pulls.create_comment.call_count == 2
