from unittest.mock import MagicMock

from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.resolve import DiscussionResolveSync, discussion_resolved_flag


def test_discussion_resolved_flag() -> None:
    assert discussion_resolved_flag({"resolved": True}) is True
    assert discussion_resolved_flag({"resolved": False}) is False
    assert (
        discussion_resolved_flag(
            {"notes": [{"resolvable": True, "resolved": True}]}
        )
        is True
    )
    assert discussion_resolved_flag({"notes": [{"body": "x"}]}) is None


def test_resolve_sync_pushes_github_on_state_change(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, 3590181680, "180239006", kind="review")
    store.set_discussion_resolved(key, "disc-1", False)

    github = MagicMock()
    github.find_review_thread_id_for_comment.return_value = "PRRT_abc"
    gitcode = MagicMock()

    sync = DiscussionResolveSync(store, github, gitcode)
    outcomes = sync.sync_pr(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        discussions=[
            {
                "id": "disc-1",
                "resolved": True,
                "notes": [{"id": "180239006", "resolvable": True, "resolved": True}],
            }
        ],
    )
    assert len(outcomes) == 1
    assert outcomes[0].writeback_ok is True
    assert outcomes[0].reason == "resolve_resolved"
    github.set_review_thread_resolved.assert_called_once_with("PRRT_abc", resolved=True)
    assert store.get_discussion_resolved(key, "disc-1") is True


def test_resolve_sync_unresolve(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, 111, "200", kind="review")
    store.set_discussion_resolved(key, "disc-2", True)
    store.set_github_review_thread_id(key, 111, "PRRT_cached")

    github = MagicMock()
    sync = DiscussionResolveSync(store, github, MagicMock())
    outcomes = sync.sync_pr(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        discussions=[
            {
                "id": "disc-2",
                "resolved": False,
                "notes": [{"id": "200", "resolvable": True, "resolved": False}],
            }
        ],
    )
    assert outcomes[0].reason == "resolve_unresolved"
    github.set_review_thread_resolved.assert_called_once_with(
        "PRRT_cached", resolved=False
    )
    github.find_review_thread_id_for_comment.assert_not_called()


def test_first_sight_unresolved_only_baselines(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, 111, "200", kind="review")
    github = MagicMock()
    sync = DiscussionResolveSync(store, github, MagicMock())
    outcomes = sync.sync_pr(
        sync_key=key,
        gitcode_owner="org",
        gitcode_repo="mirror",
        gitcode_pr=10,
        github_repo="acme/demo",
        github_pr=1,
        discussions=[
            {
                "id": "disc-new",
                "resolved": False,
                "notes": [{"id": "200", "resolvable": True, "resolved": False}],
            }
        ],
    )
    assert outcomes == []
    assert store.get_discussion_resolved(key, "disc-new") is False
    github.set_review_thread_resolved.assert_not_called()


def test_reverse_resolve_pushes_gitcode(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, 111, "200", kind="review")
    store.set_discussion_resolved(key, "disc-1", False)

    github = MagicMock()
    gitcode = MagicMock()
    sync = DiscussionResolveSync(store, github, gitcode)
    with (
        __import__("unittest.mock", fromlist=["patch"]).patch(
            "bot2_ci_writeback.sync.resolve.list_mr_discussions",
            return_value=[
                {
                    "id": "disc-1",
                    "resolved": False,
                    "notes": [{"id": "200", "resolvable": True, "resolved": False}],
                }
            ],
        ),
        __import__("unittest.mock", fromlist=["patch"]).patch(
            "bot2_ci_writeback.sync.resolve.set_mr_discussion_resolved"
        ) as set_resolved,
    ):
        outcome = sync.apply_github_resolve_to_gitcode(
            sync_key=key,
            gitcode_owner="org",
            gitcode_repo="mirror",
            gitcode_pr=10,
            github_repo="acme/demo",
            github_pr=1,
            github_comment_id=111,
            resolved=True,
            thread_id="PRRT_x",
        )
    assert outcome.writeback_ok is True
    assert outcome.reason == "reverse_resolve_resolved"
    set_resolved.assert_called_once()
    assert store.get_discussion_resolved(key, "disc-1") is True
    assert store.get_github_review_thread_id(key, 111) == "PRRT_x"


def test_reverse_resolve_skips_when_already_synced(tmp_path) -> None:
    store = StateStore(tmp_path / "state.json")
    key = StateStore.gitcode_pr_key("org", "mirror", 10)
    store.mark_gitcode_comment_from_github(key, 111, "200", kind="review")
    store.set_discussion_resolved(key, "disc-1", True)

    sync = DiscussionResolveSync(store, MagicMock(), MagicMock())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "bot2_ci_writeback.sync.resolve.list_mr_discussions",
        return_value=[
            {
                "id": "disc-1",
                "notes": [{"id": "200", "resolvable": True, "resolved": True}],
            }
        ],
    ):
        outcome = sync.apply_github_resolve_to_gitcode(
            sync_key=key,
            gitcode_owner="org",
            gitcode_repo="mirror",
            gitcode_pr=10,
            github_repo="acme/demo",
            github_pr=1,
            github_comment_id=111,
            resolved=True,
        )
    assert outcome.skipped is True
    assert outcome.reason == "reverse_resolve_already_synced"


def test_set_mr_discussion_resolved_builds_put() -> None:
    from bot2_ci_writeback.writeback.gitcode_discussion_reply import (
        set_mr_discussion_resolved,
    )

    client = MagicMock()
    client.base_url = "https://gitcode.com/api/v5"
    client._repo_path = MagicMock(
        return_value="/api/v5/repos/org/mirror/pulls/10/comments/abc"
    )
    set_mr_discussion_resolved(
        client,
        owner="org",
        repo="mirror",
        mr=10,
        discussion_id="abc",
        resolved=True,
    )
    method, path = client.request.call_args.args[:2]
    assert method == "PUT"
    assert path == "/api/v5/repos/org/mirror/pulls/10/comments/abc"
    assert client.request.call_args.kwargs["json"] == {"resolved": True}
    client._repo_path.assert_called_once_with(
        "pulls",
        10,
        "comments",
        "abc",
        owner="org",
        repo="mirror",
    )
