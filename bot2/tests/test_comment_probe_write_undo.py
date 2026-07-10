from pathlib import Path
from unittest.mock import patch

import httpx

from bot2_ci_writeback.comment_sync_probe import (
    _expand_comment_ids_with_parents,
    _undo_probe_comments,
)
from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.scanner.ci_comment import GitCodeComment
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient


def test_expand_comment_ids_includes_parent_chain() -> None:
    comments = {
        "1": GitCodeComment(comment_id="1", body="root"),
        "2": GitCodeComment(
            comment_id="2",
            body="reply",
            parent_comment_id="1",
            is_reply=True,
        ),
    }
    expanded = _expand_comment_ids_with_parents(comments, {"2"})
    assert expanded == ["1", "2"]


def test_clear_probe_comment_record(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "probe.json")
    sync_key = "openJiuwen/agent-core#1854"
    payload = WritebackPayload(
        github_repo="openJiuwen-ai/agent-core",
        github_pr=15,
        head_sha="abc123",
        status=CIStatus.UNKNOWN,
        comment_body="body",
        gitcode_comment_id="100",
    )
    store.mark_comment_synced(sync_key, "100")
    store.mark_github_comment_id(sync_key, "100", 999001)
    store.mark_written(payload, written_at="now")
    github_id = store.clear_probe_comment_record(sync_key, "100")
    assert github_id == 999001
    assert "100" not in store.get_synced_comment_ids(sync_key)
    assert store.get_github_comment_id(sync_key, "100") is None
    assert not store.is_duplicate(payload)
    reloaded = StateStore(tmp_path / "probe.json")
    assert "100" not in reloaded.get_synced_comment_ids(sync_key)


def test_undo_probe_comments_deletes_github_and_clears_state(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "probe.json")
    sync_key = "openJiuwen/agent-core#1854"
    store.mark_comment_synced(sync_key, "100")
    store.mark_github_comment_id(sync_key, "100", 424242)
    github = GitHubWritebackClient("token")
    try:
        with patch.object(github, "delete_issue_comment") as delete:
            report = _undo_probe_comments(
                store=store,
                github=github,
                sync_key=sync_key,
                github_repo="openJiuwen-ai/agent-core",
                comment_ids={"100"},
            )
        delete.assert_called_once_with(424242)
        assert report["deleted"] == [
            {
                "gitcode_comment_id": "100",
                "github_comment_id": 424242,
                "comment_kind": "issue",
            }
        ]
        assert "100" not in store.list_probe_github_comment_ids(sync_key)
    finally:
        github.close()


def test_undo_clears_synced_state_without_github_mapping(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "probe.json")
    sync_key = "openJiuwen/agent-core#1854"
    payload = WritebackPayload(
        github_repo="openJiuwen-ai/agent-core",
        github_pr=15,
        head_sha="abc123",
        status=CIStatus.UNKNOWN,
        comment_body="reply",
        gitcode_comment_id="178729877",
    )
    store.mark_comment_synced(sync_key, "178729877")
    store.mark_written(payload, written_at="now")
    github = GitHubWritebackClient("token")
    try:
        report = _undo_probe_comments(
            store=store,
            github=github,
            sync_key=sync_key,
            github_repo="openJiuwen-ai/agent-core",
            comment_ids={"178729877"},
        )
        assert report["deleted"] == []
        assert report["cleared_without_github_mapping"] == ["178729877"]
        assert "178729877" not in store.get_synced_comment_ids(sync_key)
        assert not store.is_duplicate(payload)
    finally:
        github.close()


def test_delete_issue_comment_ignores_404() -> None:
    client = GitHubWritebackClient("token")
    request = httpx.Request("DELETE", "https://api.github.com/issues/comments/1")
    response = httpx.Response(404, request=request)
    try:
        with patch.object(client._http, "delete", return_value=response):
            client.delete_issue_comment(1)
    finally:
        client.close()
