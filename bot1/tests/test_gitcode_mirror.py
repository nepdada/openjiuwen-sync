from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot1_pr_mirror.gitcode_mirror import (
    GitCodeMirrorService,
    is_missing_mirror_branch_error,
    parse_duplicate_open_mr_number,
)


def _service(
    client: MagicMock,
    *,
    mr_owner: str = "org",
    mr_repo: str = "mirror",
    branch_owner: str | None = None,
    branch_repo: str | None = None,
    **kwargs,
) -> GitCodeMirrorService:
    return GitCodeMirrorService(
        client,
        mr_owner=mr_owner,
        mr_repo=mr_repo,
        branch_owner=branch_owner or mr_owner,
        branch_repo=branch_repo or mr_repo,
        codearts_test_env="ci",
        **kwargs,
    )


def test_trigger_ci_adds_testers_before_request_test() -> None:
    client = MagicMock()
    client.users.me.return_value = MagicMock(login="bot-ci")
    client.pulls.add_testers.return_value = []
    client.pulls.request_test.return_value = None

    mirror = _service(client, gitcode_testers=("my-tester",))

    assert mirror.trigger_codearts_ci(15) is True
    client.pulls.add_testers.assert_called_once_with(
        number=15,
        testers=["my-tester"],
        owner="org",
        repo="mirror",
    )
    client.pulls.request_test.assert_called_once()


def test_update_mirror_pr_refreshes_description_only(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    client = MagicMock()
    client.pulls.update.return_value = MagicMock(number=9, iid=9)
    client.pulls.get.return_value = {
        "description": (
            "<!-- bot1-mirror-meta -->\n"
            "head_sha: abc1234567890abcdef1234567890abcdef1234\n"
            "<!-- /bot1-mirror-meta -->\n\n"
            "GitHub author: [@alice](https://gitcode.com/alice)\n\n"
            "<!-- bot1-related-issues -->\n"
            "Linked Closing Issues:\n"
            "- [#24](https://gitcode.com/o/r/issues/24)\n"
            "<!-- /bot1-related-issues -->\n"
        )
    }

    mirror = _service(client)

    ok = mirror.update_mirror_pr(
        9,
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="new title",
        github_pr_url="https://github.com/a/b/pull/1",
        github_user="alice",
        github_pr_body="Source body from GitHub",
    )

    assert ok is True
    client.pulls.update.assert_called()
    kwargs = client.pulls.update.call_args.kwargs
    assert kwargs["number"] == 9
    assert kwargs["title"] == "[mirror] a/b#1: new title"
    assert "head_sha: abc1234567890abcdef1234567890abcdef1234" in kwargs["body"]
    assert "[@alice](https://gitcode.com/alice)" in kwargs["body"]
    assert "<!-- bot1-source-body -->" in kwargs["body"]
    assert "Source body from GitHub" in kwargs["body"]
    assert "<!-- bot1-related-issues -->" in kwargs["body"]
    assert "#24" in kwargs["body"]
    assert "Paired: [GitHub #1](https://github.com/a/b/pull/1) ↔ [GitCode !9](https://gitcode.com/org/mirror/merge_requests/9)" in kwargs["body"]
    assert "GitHub PR:" not in kwargs["body"]
    client.issues.update.assert_not_called()


def test_update_mirror_pr_tries_issues_fallback(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    client = MagicMock()
    stale = {"description": "head_sha: oldsha0000000000000000000000000000000000"}
    fresh = {
        "description": "<!-- bot1-mirror-meta -->\nhead_sha: abc1234567890abcdef1234567890abcdef1234"
    }
    # Extra initial get for merge_mirror_body_metadata, then two pulls.update
    # verifies, then issues.update verify.
    client.pulls.get.side_effect = [stale, stale, stale, fresh]
    client.pulls.update.return_value = MagicMock(number=9, iid=9)

    mirror = _service(client)

    ok = mirror.update_mirror_pr(
        9,
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    assert ok is True
    client.issues.update.assert_called_once()


def test_update_mirror_pr_returns_false_when_description_and_comment_fail(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    client = MagicMock()
    client.pulls.get.return_value = {
        "description": "head_sha: oldsha0000000000000000000000000000000000"
    }
    client.pulls.update.return_value = MagicMock(number=9, iid=9)
    client.issues.update.return_value = None
    client.issues.create_comment.side_effect = GitCodeHTTPStatusError("denied", status_code=403)

    mirror = _service(client)

    ok = mirror.update_mirror_pr(
        9,
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    assert ok is False
    client.issues.create_comment.assert_called_once()


def test_update_mirror_pr_posts_comment_when_description_stays_stale(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    client = MagicMock()
    client.pulls.get.return_value = {
        "description": "head_sha: oldsha0000000000000000000000000000000000"
    }
    client.pulls.update.return_value = MagicMock(number=9, iid=9)
    client.issues.update.return_value = None
    client.issues.create_comment.return_value = MagicMock(id=1001)

    mirror = _service(client)

    ok = mirror.update_mirror_pr(
        9,
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    assert ok is True
    comment_body = client.issues.create_comment.call_args.kwargs["body"]
    assert "<!-- bot1-mirror-meta-comment -->" in comment_body
    assert "abc1234567890abcdef1234567890abcdef1234" in comment_body


def test_update_mirror_pr_uses_branch_client_for_external_branch_repo(monkeypatch) -> None:
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", lambda _s: None)
    mr_client = MagicMock()
    branch_client = MagicMock()
    branch_client.pulls.update.return_value = MagicMock(number=9, iid=9)
    branch_client.pulls.get.return_value = {
        "description": "head_sha: abc1234567890abcdef1234567890abcdef1234"
    }

    mirror = GitCodeMirrorService(
        mr_client,
        branch_client=branch_client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
        codearts_test_env="ci",
    )

    mirror.update_mirror_pr(
        9,
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="new title",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    mr_client.pulls.update.assert_not_called()
    branch_client.pulls.update.assert_called()
    branch_client.pulls.get.assert_called()


def test_create_mirror_pr_applies_github_mirror_label() -> None:
    client = MagicMock()
    client.pulls.create.return_value = MagicMock(number=9, iid=9)

    mirror = _service(client)

    mirror.create_mirror_pr(
        mirror_branch="github-pr-1-abc1234",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
        github_user="alice",
    )

    assert client.pulls.create.call_args.kwargs["labels"] == ["github-mirror"]
    body = client.pulls.create.call_args.kwargs["body"]
    assert "github_user: alice" in body
    assert "GitHub author:" not in body


def test_mark_github_mirror_label() -> None:
    client = MagicMock()
    mirror = _service(client)

    mirror.mark_github_mirror_label(12)

    client.pulls.add_labels.assert_called_once_with(
        number=12,
        labels=["github-mirror"],
        owner="org",
        repo="mirror",
    )


def test_sync_github_labels_preserves_gitcode_managed_labels() -> None:
    client = MagicMock()
    client.pulls.list_labels.return_value = [
        {"name": "github-mirror"},
        {"name": "openJiuwen-cla/yes"},
        {"name": "old-human-label"},
    ]
    client.labels.list.return_value = [{"name": "kind/bug"}]
    mirror = _service(client)

    mirror.sync_github_labels(12, ("kind/bug", "area/ci"))

    client.labels.create.assert_called_once_with(
        name="area/ci",
        color="#ededed",
        owner="org",
        repo="mirror",
    )
    client.pulls.replace_labels.assert_called_once_with(
        number=12,
        labels=["github-mirror", "openJiuwen-cla/yes", "kind/bug", "area/ci"],
        owner="org",
        repo="mirror",
    )


def test_sync_github_labels_skips_unchanged_set() -> None:
    client = MagicMock()
    client.pulls.list_labels.return_value = [
        {"name": "github-mirror"},
        {"name": "kind/bug"},
    ]
    client.labels.list.return_value = [{"name": "kind/bug"}]
    mirror = _service(client)

    mirror.sync_github_labels(12, ("kind/bug",))

    client.pulls.replace_labels.assert_not_called()


def test_create_mirror_pr_does_not_assign_testers() -> None:
    client = MagicMock()
    client.pulls.create.return_value = MagicMock(number=9, iid=9)

    mirror = _service(client, gitcode_testers=("ci-bot",))

    number = mirror.create_mirror_pr(
        mirror_branch="github-pr-1-abc1234",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    assert number == 9
    client.pulls.add_labels.assert_not_called()
    assert "testers" not in client.pulls.create.call_args.kwargs


def test_create_mirror_pr_uses_github_base_branch() -> None:
    client = MagicMock()
    client.pulls.create.return_value = MagicMock(number=9, iid=9)

    mirror = _service(client)

    mirror.create_mirror_pr(
        mirror_branch="github-pr-1-abc1234",
        github_pr=1,
        head_repo="a/b",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="a/b",
        base_ref="develop",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/a/b/pull/1",
    )

    assert client.pulls.create.call_args.kwargs["base"] == "develop"


def test_create_mirror_pr_uses_fork_for_external_branch_repo() -> None:
    mr_client = MagicMock()
    branch_client = MagicMock()
    branch_client.pulls.create.return_value = MagicMock(number=29, iid=29)

    mirror = GitCodeMirrorService(
        mr_client,
        branch_client=branch_client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
        codearts_test_env="ci",
    )

    number = mirror.create_mirror_pr(
        mirror_branch="github-pr-22",
        github_pr=22,
        head_repo="openJiuwen-ai/test-sync",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="openJiuwen-ai/test-sync",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/openJiuwen-ai/test-sync/pull/22",
    )

    assert number == 29
    mr_client.pulls.create.assert_not_called()
    kwargs = branch_client.pulls.create.call_args.kwargs
    assert kwargs["owner"] == "openJiuwen"
    assert kwargs["repo"] == "test-sync"
    assert kwargs["head"] == "openjiuwen-sync:github-pr-22"
    assert kwargs["fork_path"] == "openjiuwen-sync/bot1-branches-test-sync"
    assert kwargs["base"] == "main"


def test_create_mirror_pr_uses_mr_client_when_branch_repo_is_target() -> None:
    client = MagicMock()
    client.pulls.create.return_value = MagicMock(number=29, iid=29)

    mirror = _service(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="bot1-ci-branches",
    )

    number = mirror.create_mirror_pr(
        mirror_branch="github-pr-22",
        github_pr=22,
        head_repo="openJiuwen-ai/test-sync",
        head_ref="feature",
        head_sha="abc1234567890abcdef1234567890abcdef1234",
        base_repo="openJiuwen-ai/test-sync",
        base_ref="main",
        base_sha="def",
        github_pr_title="t",
        github_pr_url="https://github.com/openJiuwen-ai/test-sync/pull/22",
    )

    assert number == 29
    kwargs = client.pulls.create.call_args.kwargs
    assert kwargs["owner"] == "openJiuwen"
    assert kwargs["repo"] == "test-sync"
    assert kwargs["head"] == "openJiuwen:github-pr-22"
    assert kwargs["fork_path"] == "openJiuwen/bot1-ci-branches"
    assert kwargs["base"] == "main"


def test_find_open_mirror_pr_by_branch_when_metadata_missing() -> None:
    client = MagicMock()
    client.pulls.list.return_value = [
        MagicMock(
            number=34,
            source_branch="openjiuwen-sync:github-pr-24",
            body="manual edit without bot metadata",
            description="manual edit without bot metadata",
            state="opened",
        )
    ]
    client.pulls.get.return_value = MagicMock(state="opened", data={"state": "opened"})

    mirror = GitCodeMirrorService(
        client,
        branch_client=MagicMock(),
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-test-sync",
        codearts_test_env="ci",
    )

    assert mirror.find_open_mirror_pr(github_pr=24, mirror_branch="github-pr-24") == 34


def test_parse_duplicate_open_mr_number() -> None:
    exc = GitCodeHTTPStatusError(
        "duplicate",
        status_code=409,
        payload={
            "error_message": (
                "Another open merge request already exists for this source branch: !34"
            ),
        },
    )
    assert parse_duplicate_open_mr_number(exc) == 34


def test_find_open_mirror_pr_matches_owner_prefixed_source_branch() -> None:
    client = MagicMock()
    client.pulls.list.return_value = [
        MagicMock(
            number=29,
            body="\n".join(
                [
                    "<!-- bot1-mirror-meta -->",
                    "github_pr: 22",
                    "head_sha: abc1234567890abcdef1234567890abcdef1234",
                    "base_repo: openJiuwen-ai/test-sync",
                    "base_ref: main",
                    "head_repo: openJiuwen-ai/test-sync",
                    "head_ref: feature",
                    "<!-- /bot1-mirror-meta -->",
                ]
            ),
            source_branch="openJiuwen:github-pr-22",
        )
    ]

    mirror = _service(client)
    assert mirror.find_open_mirror_pr(github_pr=22, mirror_branch="github-pr-22") == 29


def test_is_missing_mirror_branch_error() -> None:
    exc = GitCodeHTTPStatusError(
        "missing branch",
        status_code=404,
        payload={
            "error_message": "Can not find the branch: github-pr-15 in project: bot1-branches-agent-core"
        },
    )
    assert is_missing_mirror_branch_error(exc) is True

    other = GitCodeHTTPStatusError("not found", status_code=404, payload={"error_message": "project not found"})
    assert is_missing_mirror_branch_error(other) is False


def test_mirror_branch_exists() -> None:
    branch_client = MagicMock()
    mirror = GitCodeMirrorService(
        MagicMock(),
        branch_client=branch_client,
        mr_owner="openJiuwen",
        mr_repo="agent-core",
        branch_owner="openjiuwen-sync",
        branch_repo="bot1-branches-agent-core",
        codearts_test_env="ci",
    )
    assert mirror.mirror_branch_exists("github-pr-15") is True

    branch_client.branches.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)
    assert mirror.mirror_branch_exists("github-pr-15") is False


def test_branch_points_to_sha_uses_branch_repo() -> None:
    mr_client = MagicMock()
    branch_client = MagicMock()
    branch_client.branches.get.return_value = MagicMock(
        commit=MagicMock(id="abc1234567890abcdef1234567890abcdef1234")
    )

    mirror = GitCodeMirrorService(
        mr_client,
        branch_client=branch_client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="bot1-ci-branches",
        codearts_test_env="ci",
    )

    assert mirror.branch_points_to_sha("github-pr-22", "abc1234567890abcdef1234567890abcdef1234") is True
    branch_client.branches.get.assert_called_once_with(
        branch="github-pr-22",
        owner="openJiuwen",
        repo="bot1-ci-branches",
    )
    mr_client.branches.get.assert_not_called()


def test_is_mirror_pr_open() -> None:
    client = MagicMock()
    mirror = _service(client)

    client.pulls.get.return_value = {"state": "open"}
    assert mirror.is_mirror_pr_open(17) is True

    client.pulls.get.return_value = {"state": "closed"}
    assert mirror.is_mirror_pr_open(17) is False

    client.pulls.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)
    assert mirror.is_mirror_pr_open(17) is False


@pytest.mark.parametrize(
    ("pull", "expected"),
    [
        ({"state": "open"}, "open"),
        ({"state": "opened"}, "open"),
        ({"state": "closed"}, "closed"),
        ({"state": "merged"}, "merged"),
        ({"state": "closed", "merged_at": "2026-11-16T08:00:00+08:00"}, "merged"),
        ({"state": "closed", "merged": True}, "merged"),
        ({"state": "closed", "merged_at": None, "merged": False}, "closed"),
        (SimpleNamespace(state="merged", merged_at=None, merged=None), "merged"),
        (SimpleNamespace(state="open", merged_at=None, merged=None), "open"),
    ],
)
def test_get_mirror_pr_state(pull, expected) -> None:
    client = MagicMock()
    client.pulls.get.return_value = pull

    assert _service(client).get_mirror_pr_state(17) == expected


def test_get_mirror_pr_state_missing_on_404() -> None:
    client = MagicMock()
    client.pulls.get.side_effect = GitCodeHTTPStatusError("missing", status_code=404)

    assert _service(client).get_mirror_pr_state(17) == "missing"


def test_get_mirror_pr_state_raises_other_errors() -> None:
    client = MagicMock()
    client.pulls.get.side_effect = GitCodeHTTPStatusError("busy", status_code=429)

    with pytest.raises(GitCodeHTTPStatusError):
        _service(client).get_mirror_pr_state(17)


def test_wait_until_merged_polls_until_state_changes(monkeypatch) -> None:
    clock = {"now": 100.0}
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", fake_sleep)
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.monotonic", lambda: clock["now"])
    client = MagicMock()
    client.pulls.get.side_effect = [{"state": "open"}, {"state": "open"}, {"state": "merged"}]

    state = _service(client).wait_until_merged(17, timeout_seconds=30, interval_seconds=3)

    assert state == "merged"
    assert client.pulls.get.call_count == 3
    assert sleeps == [3, 3]


def test_wait_until_merged_gives_up_after_timeout(monkeypatch) -> None:
    clock = {"now": 100.0}

    def fake_sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", fake_sleep)
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.monotonic", lambda: clock["now"])
    client = MagicMock()
    client.pulls.get.return_value = {"state": "open"}

    state = _service(client).wait_until_merged(17, timeout_seconds=10, interval_seconds=3)

    assert state == "open"
    # polls at t=0, 3, 6, 9 and a last short wait to the 10s deadline
    assert client.pulls.get.call_count == 5
    assert clock["now"] == pytest.approx(110.0)


def test_wait_until_merged_checks_once_without_timeout(monkeypatch) -> None:
    sleep = MagicMock()
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", sleep)
    client = MagicMock()
    client.pulls.get.return_value = {"state": "open"}

    state = _service(client).wait_until_merged(17, timeout_seconds=0, interval_seconds=3)

    assert state == "open"
    assert client.pulls.get.call_count == 1
    sleep.assert_not_called()


def test_wait_until_merged_returns_closed_without_polling(monkeypatch) -> None:
    sleep = MagicMock()
    monkeypatch.setattr("bot1_pr_mirror.gitcode_mirror.time.sleep", sleep)
    client = MagicMock()
    client.pulls.get.return_value = {"state": "closed"}

    state = _service(client).wait_until_merged(17, timeout_seconds=30, interval_seconds=3)

    assert state == "closed"
    assert client.pulls.get.call_count == 1
    sleep.assert_not_called()


def test_close_mirror_pr_ignores_already_closed() -> None:
    client = MagicMock()
    client.pulls.update.side_effect = GitCodeHTTPStatusError(
        "bad request",
        status_code=400,
        payload={"error_message": "cannot be closed"},
    )

    mirror = _service(client)

    mirror.close_mirror_pr(8733068)


def _pull(number: int, body: str, source_branch: str = "") -> MagicMock:
    pull = MagicMock()
    pull.number = number
    pull.iid = number
    pull.body = body
    pull.source_branch = source_branch
    return pull


def test_list_open_mirror_prs_paginates_beyond_first_page() -> None:
    meta = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 1351\n"
        "head_sha: 995284fef3bee6328d815c6beec08f7d1c6c3ee0\n"
        "base_repo: mindspore-ai/hyper-parallel\n"
        "base_ref: master\n"
        "<!-- /bot1-mirror-meta -->"
    )
    page1 = [_pull(i, "no meta") for i in range(100)]
    page2 = [_pull(1872, meta, source_branch="github-pr-1351")]

    client = MagicMock()
    client.pulls.list.side_effect = [page1, page2]

    mirror = _service(client)

    matches = mirror.list_open_mirror_prs(github_pr=1351)

    assert matches == [(1872, "github-pr-1351", "995284fef3bee6328d815c6beec08f7d1c6c3ee0")]
    assert client.pulls.list.call_args_list[0].kwargs["page"] == 1
    assert client.pulls.list.call_args_list[1].kwargs["page"] == 2


def test_list_open_mirror_prs_stops_after_partial_page() -> None:
    client = MagicMock()
    client.pulls.list.side_effect = [[_pull(1, "x")]]

    mirror = _service(client)

    assert mirror.list_open_mirror_prs(github_pr=1) == []
    assert client.pulls.list.call_count == 1


def test_list_open_mirror_prs_handles_non_list_response() -> None:
    client = MagicMock()
    client.pulls.list.return_value = {"open": 5}

    mirror = _service(client)

    assert mirror.list_open_mirror_prs(github_pr=1) == []


def test_list_all_open_mirror_metas_paginates_and_parses() -> None:
    meta1351 = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 1351\n"
        "head_sha: 995284fef3bee6328d815c6beec08f7d1c6c3ee0\n"
        "base_repo: mindspore-ai/hyper-parallel\n"
        "base_ref: master\n"
        "<!-- /bot1-mirror-meta -->"
    )
    meta2000 = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 2000\n"
        "head_sha: 1111111111111111111111111111111111111111\n"
        "base_repo: mindspore-ai/hyper-parallel\n"
        "base_ref: master\n"
        "<!-- /bot1-mirror-meta -->"
    )
    page1 = [_pull(i, "no meta") for i in range(100)]
    page2 = [_pull(1872, meta1351, source_branch="github-pr-1351"), _pull(2001, meta2000)]

    client = MagicMock()
    client.pulls.list.side_effect = [page1, page2]

    mirror = _service(client)

    metas = mirror.list_all_open_mirror_metas()

    assert metas == [
        (1872, 1351, "995284fef3bee6328d815c6beec08f7d1c6c3ee0"),
        (2001, 2000, "1111111111111111111111111111111111111111"),
    ]
