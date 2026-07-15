from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.reverse import ReverseCommentSync
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService


def test_reverse_sync_writes_and_records_state(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_github_comment_id(key, "gc-root", 50, kind="issue")

    github = MagicMock()
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-new")
    writeback = GitCodeWritebackService(client)
    sync = ReverseCommentSync(store, github, writeback)

    comments = [
        GitHubPRComment(
            comment_id=51,
            body="reply body",
            author="bob",
            in_reply_to=50,
        ),
        GitHubPRComment(comment_id=52, body="top", author="alice"),
    ]
    results = sync.sync_comments(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        comments=comments,
    )
    written = [r for r in results if not r.skipped]
    assert len(written) == 2
    assert store.get_synced_github_comment_ids(key) == {"51", "52"}
    assert store.get_gitcode_comment_id_from_github(key, "51") == "gc-new"
    # Reply without thread API → fallback attribution.
    reply_bodies = [
        call.kwargs["body"] for call in client.pulls.create_comment.call_args_list
    ]
    assert any("回复 @" in body for body in reply_bodies)


def test_reverse_sync_skips_already_synced(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, "99", "gc-old", kind="issue")
    github = MagicMock()
    client = MagicMock()
    writeback = GitCodeWritebackService(client)
    sync = ReverseCommentSync(store, github, writeback)
    results = sync.sync_comments(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        comments=[GitHubPRComment(comment_id=99, body="again", author="alice")],
    )
    assert results[0].skipped is True
    client.pulls.create_comment.assert_not_called()
