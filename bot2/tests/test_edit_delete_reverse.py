"""Cover gitcode→github edit/delete paths in CommentEditDeleteSync."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.comment_hash import hash_comment_body
from bot2_ci_writeback.sync.edit_delete import CommentEditDeleteSync
from bot2_ci_writeback.writeback.github_comment_format import format_github_to_gitcode_comment
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from shared.gitcode_comments.format import format_writeback_comment


def _sync(store: StateStore, github: MagicMock | None = None) -> CommentEditDeleteSync:
    return CommentEditDeleteSync(
        store,
        github=github or MagicMock(),
        gitcode_writeback=MagicMock(spec=GitCodeWritebackService),
    )


def test_gitcode_edit_unmapped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    result = _sync(store).apply_gitcode_edit_to_github(
        sync_key=key,
        github_repo="gh/r",
        github_pr=1,
        gitcode_comment_id="gc1",
        body="x",
    )
    assert result.skipped is True
    assert result.reason == "unmapped"


def test_gitcode_edit_echo_skipped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc1", 50, kind="issue")
    outbound = format_writeback_comment(head_sha="abc", body="hello", stale=False)
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc1",
        github_comment_id=50,
        body_hash=hash_comment_body(outbound),
        last_write_source="gitcode",
        last_write_at="t",
    )
    github = MagicMock()
    result = _sync(store, github).apply_gitcode_edit_to_github(
        sync_key=key,
        github_repo="gh/r",
        github_pr=1,
        gitcode_comment_id="gc1",
        body="hello",
        head_sha="abc",
    )
    assert result.skipped is True
    assert result.reason == "echo"
    github.update_issue_comment.assert_not_called()


def test_gitcode_edit_updates_issue_comment(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc1", 50, kind="issue")
    github = MagicMock()
    result = _sync(store, github).apply_gitcode_edit_to_github(
        sync_key=key,
        github_repo="gh/r",
        github_pr=1,
        gitcode_comment_id="gc1",
        body="updated",
        head_sha="deadbeef",
    )
    assert result.ok is True
    github.update_issue_comment.assert_called_once()
    written = github.update_issue_comment.call_args.args[2]
    assert "updated" in written
    meta = store.get_comment_sync_meta(key, "gc", "gc1")
    assert meta is not None
    assert meta["last_write_source"] == "gitcode"


def test_gitcode_edit_of_github_origin_strips_wrapper(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 50, "gc1", kind="review")
    store.mark_github_comment_id(key, "gc1", 50, kind="review")
    github = MagicMock()
    wrapped = format_github_to_gitcode_comment(author="alice", body="plain edit")
    result = _sync(store, github).apply_gitcode_edit_to_github(
        sync_key=key,
        github_repo="gh/r",
        github_pr=1,
        gitcode_comment_id="gc1",
        body=wrapped,
    )
    assert result.ok is True
    github.update_pull_review_comment.assert_called_once_with("gh/r", 50, "plain edit")


def test_gitcode_delete_unmapped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    result = _sync(store).apply_gitcode_delete_to_github(
        sync_key=key, github_repo="gh/r", gitcode_comment_id="missing"
    )
    assert result.skipped is True
    assert result.reason == "unmapped"


def test_gitcode_delete_issue_and_review(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc-issue", 10, kind="issue")
    store.mark_github_comment_id(key, "gc-review", 20, kind="review")
    github = MagicMock()
    sync = _sync(store, github)
    assert sync.apply_gitcode_delete_to_github(
        sync_key=key, github_repo="gh/r", gitcode_comment_id="gc-issue"
    ).ok
    github.delete_issue_comment_in_repo.assert_called_once_with("gh/r", 10)
    assert store.find_github_id_for_gitcode_comment(key, "gc-issue") is None

    assert sync.apply_gitcode_delete_to_github(
        sync_key=key, github_repo="gh/r", gitcode_comment_id="gc-review"
    ).ok
    github.delete_pull_review_comment.assert_called_once_with("gh/r", 20)


def test_gitcode_delete_swallows_github_errors(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc1", 10, kind="issue")
    github = MagicMock()
    github.delete_issue_comment_in_repo.side_effect = RuntimeError("boom")
    result = _sync(store, github).apply_gitcode_delete_to_github(
        sync_key=key, github_repo="gh/r", gitcode_comment_id="gc1"
    )
    assert result.ok is True
    assert store.find_github_id_for_gitcode_comment(key, "gc1") is None


def test_github_edit_empty_body_skipped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc1", 5, kind="issue")
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    # Forward body that strips to empty.
    empty_wrapped = format_writeback_comment(head_sha="abc", body="   ", stale=False)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=5,
        author="bot",
        body=empty_wrapped,
    )
    assert result.skipped is True
    assert result.reason == "empty_body"
    gitcode_wb.update_pull_comment.assert_not_called()


def test_github_delete_exception_still_clears(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 5, "gc5")
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    gitcode_wb.delete_pull_comment.side_effect = RuntimeError("gone")
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_delete_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=5,
    )
    assert result.ok is True
    assert store.find_gitcode_id_for_github_comment(key, 5) is None
