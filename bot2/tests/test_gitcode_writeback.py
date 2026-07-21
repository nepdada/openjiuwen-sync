from types import SimpleNamespace
from unittest.mock import MagicMock

from bot2_ci_writeback.models.reverse import GitHubPRComment
from bot2_ci_writeback.writeback.gitcode_writeback import (
    GitCodeWritebackService,
    ParentContext,
)
from bot2_ci_writeback.writeback.github_comment_format import REVERSE_META_START


def test_writeback_posts_pull_conversation_comment() -> None:
    client = MagicMock()
    # Prefer note_id when create returns discussion hash + note_id (live API).
    client.pulls.create_comment.return_value = SimpleNamespace(
        id="97219c08d421e55cfa841deca16a30f5d7269e10", note_id=1495107
    )
    service = GitCodeWritebackService(client)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(comment_id=99, body="hello", author="alice"),
    )
    client.pulls.create_comment.assert_called_once()
    kwargs = client.pulls.create_comment.call_args.kwargs
    assert kwargs["number"] == 10
    assert kwargs["owner"] == "org"
    assert kwargs["repo"] == "mirror"
    assert kwargs.get("path") is None
    assert REVERSE_META_START in kwargs["body"]
    assert "@alice on GitHub:" in kwargs["body"]
    assert "[@alice on GitHub]:" not in kwargs["body"]
    assert result.gitcode_comment_id == "1495107"
    assert result.comment_kind == "issue"
    assert result.used_reply_fallback is False
    # GitCode MRs are not Issues — never use issues.create_comment.
    assert not hasattr(client, "issues") or not client.issues.create_comment.called


def test_writeback_resolves_discussion_hash_when_create_omits_note_id() -> None:
    """Docs show create returns only hash id; PATCH needs numeric note_id."""
    client = MagicMock()
    disc = "97219c08d421e55cfa841deca16a30f5d7269e10"
    client.base_url = "https://api.gitcode.com/api/v5"
    client.pulls.create_comment.return_value = SimpleNamespace(id=disc)
    client.request.return_value = {
        "data": [{"id": disc, "notes": [{"id": 1495107, "body": "x"}]}],
        "end_id": None,
    }
    service = GitCodeWritebackService(client)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(comment_id=99, body="hello", author="alice"),
    )
    assert result.gitcode_comment_id == "1495107"


def test_update_pull_comment_resolves_hash_before_patch() -> None:
    client = MagicMock()
    disc = "de772738e6dab92174c0e86c052ccf9bed24f747"
    client.base_url = "https://api.gitcode.com/api/v5"
    client.request.return_value = {
        "data": [{"id": disc, "notes": [{"id": 180234823, "body": "old"}]}],
        "end_id": None,
    }
    client._repo_path = MagicMock(
        return_value="/api/v5/repos/org/mirror/pulls/comments/180234823"
    )
    service = GitCodeWritebackService(client)
    resolved = service.update_pull_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=55,
        comment_id=disc,
        body="new",
    )
    assert resolved == "180234823"
    # Prefer raw PATCH — GitCode returns empty body; SDK update_comment crashes on None.
    patch_calls = [
        c for c in client.request.call_args_list if c.args and c.args[0] == "PATCH"
    ]
    assert len(patch_calls) == 1
    assert patch_calls[0].kwargs.get("json") == {"body": "new"}
    client.pulls.update_comment.assert_not_called()


def test_update_pull_comment_empty_response_does_not_fail() -> None:
    """Reproduce production: PATCH succeeds, body is null → SDK TypeError on as_model."""
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client._repo_path = MagicMock(return_value="/api/v5/repos/o/r/pulls/comments/9")
    client.request.return_value = None
    service = GitCodeWritebackService(client)
    assert (
        service.update_pull_comment(
            gitcode_owner="o",
            gitcode_repo="r",
            gitcode_pr=1,
            comment_id="9",
            body="edited",
        )
        == "9"
    )


def test_writeback_review_success_omits_location_from_body() -> None:
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-rev-1")
    service = GitCodeWritebackService(client)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(
            comment_id=100,
            body="inline",
            author="bob",
            is_review=True,
            path="a.py",
            line=3,
            commit_id="abc",
        ),
    )
    kwargs = client.pulls.create_comment.call_args.kwargs
    assert kwargs["path"] == "a.py"
    assert kwargs["position"] == 3
    assert "_Location:" not in kwargs["body"]
    assert result.comment_kind == "review"
    assert result.gitcode_comment_id == "gc-rev-1"


def test_writeback_review_falls_back_to_pull_conversation() -> None:
    client = MagicMock()
    client.pulls.create_comment.side_effect = [
        RuntimeError("bad position"),
        SimpleNamespace(id="gc-2"),
    ]
    service = GitCodeWritebackService(client)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(
            comment_id=100,
            body="inline",
            author="bob",
            is_review=True,
            path="a.py",
            line=3,
            commit_id="abc",
        ),
    )
    assert client.pulls.create_comment.call_count == 2
    first = client.pulls.create_comment.call_args_list[0].kwargs
    second = client.pulls.create_comment.call_args_list[1].kwargs
    assert first["path"] == "a.py"
    assert second.get("path") is None
    assert "_Location: `a.py:3`_" in second["body"]
    assert result.comment_kind == "issue"
    assert result.gitcode_comment_id == "gc-2"


def test_writeback_reply_without_thread_api_uses_fallback_text() -> None:
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-3")
    service = GitCodeWritebackService(client)  # no reply_poster
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(
            comment_id=101,
            body="ack",
            author="carol",
            in_reply_to=50,
        ),
        parent=ParentContext(
            gitcode_comment_id="gc-parent",
            author="alice",
            summary="please fix",
        ),
    )
    body = client.pulls.create_comment.call_args.kwargs["body"]
    assert "> 回复 @alice / 原评论摘要：please fix" in body
    assert result.used_reply_fallback is True


def test_writeback_rejects_empty_body() -> None:
    client = MagicMock()
    service = GitCodeWritebackService(client)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(comment_id=77, body="   ", author="alice"),
    )
    assert result.skipped is True
    assert result.reason == "empty_body"
    client.pulls.create_comment.assert_not_called()


def test_writeback_uses_reply_poster_when_available() -> None:
    client = MagicMock()
    poster = MagicMock(return_value="gc-thread-9")
    service = GitCodeWritebackService(client, reply_poster=poster)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(
            comment_id=102,
            body="ack",
            author="carol",
            in_reply_to=50,
            is_review=True,
            path="test_github_0713.md",
            line=2,
            commit_id="abc",
        ),
        parent=ParentContext(gitcode_comment_id="gc-parent", author="alice", summary="x"),
    )
    poster.assert_called_once()
    reply_body = poster.call_args.args[4]
    assert "_Location:" not in reply_body
    assert "@carol on GitHub:" in reply_body
    assert "[@carol on GitHub]:" not in reply_body
    client.pulls.create_comment.assert_not_called()
    assert result.gitcode_comment_id == "gc-thread-9"
    assert result.used_reply_fallback is False
    assert result.comment_kind == "review"


def test_writeback_reply_failure_skips_new_review_thread() -> None:
    """After reply_poster fails, do not open a brand-new DiffNote discussion."""
    client = MagicMock()
    client.pulls.create_comment.return_value = SimpleNamespace(id="gc-fallback")
    poster = MagicMock(side_effect=RuntimeError("no thread"))
    service = GitCodeWritebackService(client, reply_poster=poster)
    result = service.write_comment(
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        comment=GitHubPRComment(
            comment_id=103,
            body="ack inline",
            author="carol",
            in_reply_to=50,
            is_review=True,
            path="a.py",
            line=3,
            commit_id="abc",
        ),
        parent=ParentContext(gitcode_comment_id="gc-parent", author="alice", summary="x"),
    )
    assert client.pulls.create_comment.call_count == 1
    kwargs = client.pulls.create_comment.call_args.kwargs
    assert kwargs.get("path") is None
    assert "> 回复 @alice" in kwargs["body"]
    assert result.comment_kind == "issue"
    assert result.used_reply_fallback is True
