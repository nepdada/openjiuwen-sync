"""Tests for comment edit/delete sync (hash, meta, LWW, strip wrapper)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.comment_hash import hash_comment_body
from bot2_ci_writeback.sync.edit_delete import CommentEditDeleteSync
from bot2_ci_writeback.writeback.github_comment_format import (
    format_github_to_gitcode_comment,
    strip_reverse_github_wrapper,
)
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from bot2_ci_writeback.webhook import (
    is_github_comment_mutation_event,
    parse_github_comment_mutation,
)
from shared.gitcode_comments.format import format_writeback_comment, strip_forward_writeback_wrapper


def test_hash_comment_body_stable_and_trims() -> None:
    a = hash_comment_body("hello\n")
    b = hash_comment_body("hello")
    assert a == b
    assert a.startswith("v1:")
    assert a != hash_comment_body("hello!")


def test_strip_reverse_github_wrapper() -> None:
    wrapped = format_github_to_gitcode_comment(author="alice", body="plain text")
    assert strip_reverse_github_wrapper(wrapped) == "plain text"


def test_strip_reverse_github_wrapper_legacy_bracket_form() -> None:
    legacy = "[@alice on GitHub]:\nci-pipeline\n\n<!-- bot2-github-comment-sync -->\n"
    assert strip_reverse_github_wrapper(legacy) == "ci-pipeline"


def test_strip_forward_writeback_wrapper() -> None:
    wrapped = format_writeback_comment(head_sha="abc123", body="#### 变更摘要\n\nhello", stale=False)
    assert strip_forward_writeback_wrapper(wrapped) == "#### 变更摘要\n\nhello"
    stale = format_writeback_comment(head_sha="abc", body="ci", stale=True)
    assert strip_forward_writeback_wrapper(stale) == "ci"


def test_comment_sync_meta_round_trip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc1",
        github_comment_id=99,
        body_hash="v1:abc",
        last_write_source="github",
        last_write_at="t0",
        kind="issue",
    )
    store.save()
    store2 = StateStore(tmp_path / "state.json")
    meta = store2.get_comment_sync_meta(key, "gh", 99)
    assert meta is not None
    assert meta["body_hash"] == "v1:abc"
    assert meta["peer_gc"] == "gc1"


def test_clear_comment_pair(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 10, "gc10", kind="issue")
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc10",
        github_comment_id=10,
        body_hash="v1:x",
        last_write_source="github",
        last_write_at="t",
    )
    store.clear_comment_pair(key, github_comment_id=10)
    assert store.find_gitcode_id_for_github_comment(key, 10) is None
    assert store.get_comment_sync_meta(key, "gh", 10) is None


def test_github_edit_echo_skipped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 5, "gc5")
    outbound = format_github_to_gitcode_comment(author="bob", body="hi")
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc5",
        github_comment_id=5,
        body_hash=hash_comment_body(outbound),
        last_write_source="github",
        last_write_at="t",
    )
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    github = MagicMock()
    sync = CommentEditDeleteSync(store, github=github, gitcode_writeback=gitcode_wb)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=5,
        author="bob",
        body="hi",
    )
    assert result.skipped is True
    assert result.reason == "echo"
    gitcode_wb.update_pull_comment.assert_not_called()


def test_github_edit_echo_skips_after_gitcode_forward_write(tmp_path: Path) -> None:
    """GitCode→GitHub write fires GitHub edited webhook; must not reverse-wrap GitCode."""
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc57", 99, kind="issue")
    github_body = format_writeback_comment(
        head_sha="6bf7369aa0164a1aac28d65defceceaf358f420e",
        body="#### 变更摘要\n\nhello",
        stale=False,
    )
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc57",
        github_comment_id=99,
        body_hash=hash_comment_body(github_body),
        last_write_source="gitcode",
        last_write_at="t",
    )
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=57,
        github_comment_id=99,
        author="openjiuwenai",
        body=github_body,
    )
    assert result.skipped is True
    assert result.reason == "echo"
    gitcode_wb.update_pull_comment.assert_not_called()


def test_github_edit_of_forward_comment_writes_plain_body(tmp_path: Path) -> None:
    """Real GitHub edit of a GitCode-originated mirror must not add [@user on GitHub]."""
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_github_comment_id(key, "gc57", 99, kind="issue")
    old_github_body = format_writeback_comment(head_sha="abc", body="old", stale=False)
    store.set_comment_sync_meta(
        key,
        gitcode_comment_id="gc57",
        github_comment_id=99,
        body_hash=hash_comment_body(old_github_body),
        last_write_source="gitcode",
        last_write_at="t",
    )
    new_github_body = format_writeback_comment(head_sha="abc", body="edited on github", stale=False)
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    gitcode_wb.update_pull_comment.return_value = "gc57"
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=57,
        github_comment_id=99,
        author="openjiuwenai",
        body=new_github_body,
    )
    assert result.ok is True
    assert result.skipped is False
    written = gitcode_wb.update_pull_comment.call_args.kwargs["body"]
    assert written == "edited on github"
    assert "on GitHub" not in written
    assert "bot2-ci-writeback" not in written
    assert "bot2-github-comment-sync" not in written


def test_github_edit_updates_gitcode(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 5, "gc5")
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    gitcode_wb.update_pull_comment.return_value = "gc5"
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=5,
        author="bob",
        body="new text",
    )
    assert result.ok is True
    assert result.skipped is False
    gitcode_wb.update_pull_comment.assert_called_once()
    assert gitcode_wb.update_pull_comment.call_args.kwargs["gitcode_pr"] == 1
    meta = store.get_comment_sync_meta(key, "gc", "gc5")
    assert meta is not None
    assert meta["last_write_source"] == "github"


def test_github_edit_remaps_discussion_hash_to_note_id(tmp_path: Path) -> None:
    """Existing reverse maps may store v5 create hash; update returns numeric note_id."""
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 55)
    disc = "97219c08d421e55cfa841deca16a30f5d7269e10"
    store.mark_gitcode_comment_from_github(key, 5, disc)
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    gitcode_wb.update_pull_comment.return_value = "1495107"
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=55,
        github_comment_id=5,
        author="bob",
        body="edited",
    )
    assert result.ok is True
    assert store.find_gitcode_id_for_github_comment(key, 5) == "1495107"
    meta = store.get_comment_sync_meta(key, "gc", "1495107")
    assert meta is not None
    assert store.get_comment_sync_meta(key, "gc", disc) is None


def test_github_delete_clears_maps(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    store.mark_gitcode_comment_from_github(key, 5, "gc5")
    gitcode_wb = MagicMock(spec=GitCodeWritebackService)
    gitcode_wb.delete_pull_comment.return_value = "gc5"
    sync = CommentEditDeleteSync(store, github=MagicMock(), gitcode_writeback=gitcode_wb)
    result = sync.apply_github_delete_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=5,
    )
    assert result.ok is True
    gitcode_wb.delete_pull_comment.assert_called_once()
    assert store.find_gitcode_id_for_github_comment(key, 5) is None


def test_unmapped_edit_skipped(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("o", "r", 1)
    sync = CommentEditDeleteSync(
        store, github=MagicMock(), gitcode_writeback=MagicMock(spec=GitCodeWritebackService)
    )
    result = sync.apply_github_edit_to_gitcode(
        sync_key=key,
        gitcode_owner="o",
        gitcode_repo="r",
        gitcode_pr=1,
        github_comment_id=404,
        author="x",
        body="y",
    )
    assert result.skipped is True
    assert result.reason == "unmapped"


def test_webhook_accepts_edited_deleted() -> None:
    assert is_github_comment_mutation_event(
        "issue_comment", {"action": "edited", "issue": {"number": 1, "pull_request": {}}}
    )
    assert is_github_comment_mutation_event("pull_request_review_comment", {"action": "deleted"})
    mut = parse_github_comment_mutation(
        "issue_comment",
        {
            "action": "edited",
            "repository": {"full_name": "a/b"},
            "issue": {"number": 3, "pull_request": {}},
            "comment": {"id": 9, "body": "z", "user": {"login": "u"}},
        },
    )
    assert mut is not None
    assert mut["action"] == "edited"
    assert mut["github_comment_id"] == 9
