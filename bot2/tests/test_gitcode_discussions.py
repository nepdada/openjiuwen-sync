from bot2_ci_writeback.scanner.ci_comment import GitCodeComment, collect_syncable_comments, comment_sort_key
from bot2_ci_writeback.scanner.gitcode_scanner import (
    GitCodeScanner,
    _format_v4_note_body,
    _merge_comment,
    _parse_v4_note,
)


def test_parse_v4_note_reply_links_to_root() -> None:
    discussion = {
        "id": "disc-1",
        "notes": [
            {
                "id": 100,
                "type": "DiffNote",
                "body": "root review comment",
                "created_at": "2026-01-01T00:00:00Z",
                "is_reply": False,
                "system": False,
                "author": {"username": "atomgit-bot"},
            },
            {
                "id": 101,
                "type": "DiffNote",
                "body": "This is the intended behavior according to the top-level comment",
                "created_at": "2026-01-02T00:00:00Z",
                "is_reply": True,
                "system": False,
                "author": {"username": "mingw69"},
            },
            {
                "id": 102,
                "type": "DiffNote",
                "body": "changed this line on abcdef",
                "created_at": "2026-01-03T00:00:00Z",
                "is_reply": True,
                "system": True,
                "author": {"username": "mingw69"},
            },
        ],
    }
    comments = GitCodeScanner._parse_v4_discussion_notes(discussion, source="discussions-v4")
    assert len(comments) == 2
    root, reply = comments
    assert root.comment_id == "100"
    assert root.parent_comment_id == ""
    assert reply.comment_id == "101"
    assert reply.parent_comment_id == "100"
    assert reply.is_reply is True


def test_format_v4_note_body_appends_suggestions() -> None:
    body = _format_v4_note_body(
        {
            "body": "Please update this block",
            "suggestions": [{"to": "return []"}],
        }
    )
    assert "Please update this block" in body
    assert "```suggestion" in body
    assert "return []" in body


def test_merge_comment_prefers_thread_metadata_and_longer_body() -> None:
    existing = GitCodeComment(
        comment_id="1",
        body="short",
        source="pulls-diff",
        discussion_id="disc-1",
    )
    incoming = GitCodeComment(
        comment_id="1",
        body="longer body with code snippet",
        source="discussions-v4",
        parent_comment_id="",
        is_reply=False,
        note_type="DiffNote",
    )
    merged = _merge_comment(existing, incoming)
    assert merged.body == "longer body with code snippet"
    assert merged.note_type == "DiffNote"


def test_comment_sort_key_orders_parents_before_replies() -> None:
    parent = GitCodeComment(
        comment_id="1",
        body="parent",
        created_at="2026-01-02T00:00:00Z",
    )
    child = GitCodeComment(
        comment_id="2",
        body="child",
        created_at="2026-01-01T00:00:00Z",
        parent_comment_id="1",
        is_reply=True,
    )
    ordered = sorted([child, parent], key=comment_sort_key)
    assert [item.comment_id for item in ordered] == ["1", "2"]


def test_collect_syncable_comments_keeps_thread_order() -> None:
    comments = [
        GitCodeComment(comment_id="2", body="reply", parent_comment_id="1", is_reply=True),
        GitCodeComment(comment_id="1", body="root"),
    ]
    ordered = collect_syncable_comments(comments, mode="denylist")
    assert [item.comment_id for item in ordered] == ["1", "2"]


def test_parse_v4_note_includes_review_fields() -> None:
    note = _parse_v4_note(
        {
            "id": 55,
            "body": "Please update\n```suggestion\nreturn []\n```",
            "created_at": "2026-01-02T00:00:00Z",
            "type": "DiffNote",
            "diff_file": "src/foo.py",
            "new_line": 12,
            "commit_id": "abc1234567890abcdef1234567890abcdef12345678",
            "author": {"username": "atomgit-bot"},
        },
        source="discussions-v4",
        discussion_id="disc-9",
        root_id="",
    )
    assert note is not None
    assert note.file_path == "src/foo.py"
    assert note.line == 12
    assert note.has_suggestion is True


def test_parse_v4_note_direct_helper() -> None:
    note = _parse_v4_note(
        {
            "id": 55,
            "body": "reply text",
            "created_at": "2026-01-02T00:00:00Z",
            "is_reply": True,
            "author": {"username": "mingw69"},
        },
        source="discussions-v4",
        discussion_id="disc-9",
        root_id="54",
    )
    assert note is not None
    assert note.comment_id == "55"
    assert note.parent_comment_id == "54"
    assert note.discussion_id == "disc-9"
