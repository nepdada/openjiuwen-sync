"""Tests for GitCode v5 discussion reply (thread under existing note)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from bot2_ci_writeback.writeback.gitcode_discussion_reply import (
    extract_reply_note_id,
    find_discussion_id_for_note,
    find_root_note_id_for_discussion,
    is_numeric_note_id,
    make_discussion_reply_poster,
    post_discussion_reply,
    resolve_discussion_id,
    resolve_note_id_for_comment_ref,
)


def test_find_discussion_id_for_note() -> None:
    discussions = [
        {
            "id": "disc-a",
            "notes": [{"id": 10, "body": "root"}, {"id": 11, "body": "child", "is_reply": True}],
        },
        {"id": "disc-b", "notes": [{"id": 20, "body": "other"}]},
    ]
    assert find_discussion_id_for_note(discussions, "11") == "disc-a"
    assert find_discussion_id_for_note(discussions, 20) == "disc-b"
    assert find_discussion_id_for_note(discussions, "999") is None


def test_find_root_note_id_for_discussion() -> None:
    discussions = [
        {
            "id": "97219c08d421e55cfa841deca16a30f5d7269e10",
            "notes": [{"id": 1495107, "body": "root"}, {"id": 1495108, "body": "reply"}],
        }
    ]
    assert (
        find_root_note_id_for_discussion(
            discussions, "97219c08d421e55cfa841deca16a30f5d7269e10"
        )
        == "1495107"
    )
    assert find_root_note_id_for_discussion(discussions, "missing") is None


def test_resolve_note_id_passthrough_numeric() -> None:
    client = MagicMock()
    assert (
        resolve_note_id_for_comment_ref(
            client, owner="o", repo="r", mr=1, comment_ref="1495107"
        )
        == "1495107"
    )
    client.request.assert_not_called()
    assert is_numeric_note_id("1495107")
    assert not is_numeric_note_id("97219c08d421e55cfa841deca16a30f5d7269e10")


def test_resolve_note_id_maps_discussion_hash_to_root_note() -> None:
    """v5 create returns discussion hash; PATCH needs numeric note_id."""
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    disc = "97219c08d421e55cfa841deca16a30f5d7269e10"
    client.request.return_value = {
        "data": [{"id": disc, "notes": [{"id": 1495107, "body": "hi"}]}],
        "end_id": None,
    }
    assert (
        resolve_note_id_for_comment_ref(
            client, owner="o", repo="r", mr=15, comment_ref=disc
        )
        == "1495107"
    )


def test_extract_reply_note_id_prefers_note_id_over_discussion_id() -> None:
    # v5 reply returns discussion id in ``id`` and the new note in ``note_id``.
    assert (
        extract_reply_note_id(
            {"id": "d2f7146a81ef1d1a869a3326d7a13f41565f4a00", "note_id": 180233592}
        )
        == "180233592"
    )
    assert extract_reply_note_id(SimpleNamespace(id="disc", note_id=42)) == "42"
    assert extract_reply_note_id(SimpleNamespace(id="disc", noteId=43)) == "43"
    with pytest.raises(ValueError):
        extract_reply_note_id({"id": "only-discussion-id"})


def test_resolve_discussion_id_fetches_v4_discussions() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client.request.return_value = {
        "data": [
            {"id": "disc-x", "notes": [{"id": 180231522, "body": "parent"}]},
        ],
        "end_id": None,
    }
    assert (
        resolve_discussion_id(
            client,
            owner="openJiuwen",
            repo="test-sync",
            mr=55,
            note_id="180231522",
        )
        == "disc-x"
    )
    assert client.request.call_args.args[0] == "GET"
    path = client.request.call_args.args[1]
    assert "/api/v4/projects/" in path
    assert "discussions" in path


def test_post_discussion_reply_posts_v5_and_returns_note_id() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client._repo_path = MagicMock(
        return_value=(
            "/api/v5/repos/openJiuwen/test-sync/pulls/55/"
            "discussions/disc-x/comments"
        )
    )
    client.request.side_effect = [
        {
            "data": [
                {"id": "disc-x", "notes": [{"id": 180231522, "body": "parent"}]},
            ],
        },
        {
            "id": "disc-x",
            "body": "ack",
            "note_id": 180233592,
        },
    ]
    note_id = post_discussion_reply(
        client,
        owner="openJiuwen",
        repo="test-sync",
        mr=55,
        parent_note_id="180231522",
        body="ack",
    )
    assert note_id == "180233592"
    assert client.request.call_args_list[-1] == call(
        "POST",
        "/api/v5/repos/openJiuwen/test-sync/pulls/55/discussions/disc-x/comments",
        json={"body": "ack"},
    )
    client._repo_path.assert_called_with(
        "pulls",
        55,
        "discussions",
        "disc-x",
        "comments",
        owner="openJiuwen",
        repo="test-sync",
    )


def test_post_discussion_reply_raises_when_parent_unknown() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client.request.return_value = {"data": []}
    with pytest.raises(ValueError, match="discussion"):
        post_discussion_reply(
            client,
            owner="o",
            repo="r",
            mr=1,
            parent_note_id="missing",
            body="x",
        )


def test_make_discussion_reply_poster_caches_lookup() -> None:
    client = MagicMock()
    client.base_url = "https://api.gitcode.com/api/v5"
    client._repo_path = MagicMock(
        side_effect=lambda *a, **k: (
            f"/api/v5/repos/{k['owner']}/{k['repo']}/pulls/{a[1]}/"
            f"discussions/{a[3]}/comments"
        )
    )
    client.request.side_effect = [
        {"data": [{"id": "disc-1", "notes": [{"id": 1}, {"id": 2}]}]},
        {"id": "disc-1", "note_id": 10},
        {"id": "disc-1", "note_id": 11},
    ]
    poster = make_discussion_reply_poster(client)
    assert poster("o", "r", 9, "1", "first") == "10"
    assert poster("o", "r", 9, "2", "second") == "11"
    get_calls = [c for c in client.request.call_args_list if c.args[0] == "GET"]
    assert len(get_calls) == 1
