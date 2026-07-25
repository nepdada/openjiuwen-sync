"""Resolve / discussions listing should bound pagination on fat MRs."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.resolve import DiscussionResolveSync
from bot2_ci_writeback.writeback.gitcode_discussion_reply import list_mr_discussions


def test_list_mr_discussions_respects_max_pages() -> None:
    client = MagicMock()
    client.base_url = "https://gitcode.com"
    client.request.side_effect = [
        {
            "data": [{"id": "d1", "notes": [{"id": "1"}]}],
            "end_id": "cursor-1",
        },
        {
            "data": [{"id": "d2", "notes": [{"id": "2"}]}],
            "end_id": "cursor-2",
        },
    ]
    items = list_mr_discussions(
        client, owner="org", repo="mirror", mr=10, max_pages=1
    )
    assert [d["id"] for d in items] == ["d1"]
    assert client.request.call_count == 1


def test_resolve_sync_passes_max_discussion_pages(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    github = MagicMock()
    gitcode = MagicMock()
    sync = DiscussionResolveSync(
        store, github, gitcode, max_discussion_pages=1
    )
    with patch(
        "bot2_ci_writeback.sync.resolve.list_mr_discussions",
        return_value=[],
    ) as listed:
        sync.sync_pr(
            sync_key=StateStore.gitcode_pr_key("org", "mirror", 10),
            gitcode_owner="org",
            gitcode_repo="mirror",
            gitcode_pr=10,
            github_repo="acme/demo",
            github_pr=1,
        )
    listed.assert_called_once()
    assert listed.call_args.kwargs.get("max_pages") == 1
