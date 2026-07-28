"""Tests for GitCode MR issue-link reads and neutral managed blocks."""

from __future__ import annotations

from unittest.mock import MagicMock

from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService
from bot1_pr_mirror.issue_links import (
    MANAGED_BLOCK_END,
    related_issues_block_hash,
    render_related_issues_block,
)


def _service(client: MagicMock) -> GitCodeMirrorService:
    return GitCodeMirrorService(
        client,
        mr_owner="openJiuwen",
        mr_repo="test-sync",
        branch_owner="openJiuwen",
        branch_repo="test-sync",
        codearts_test_env="ci",
    )


def test_list_linked_issue_numbers_reads_api() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = [
        MagicMock(number=20),
        {"number": 20},
        MagicMock(number=19),
        MagicMock(number=0),
    ]

    assert _service(client).list_linked_issue_numbers(9) == [20, 19]
    client.pulls.list_issues.assert_called_once_with(
        number=9, owner="openJiuwen", repo="test-sync"
    )


def test_list_linked_issue_numbers_returns_empty_on_api_error() -> None:
    client = MagicMock()
    client.pulls.list_issues.side_effect = GitCodeAPIError("boom", status_code=500)

    assert _service(client).list_linked_issue_numbers(9) == []


def test_list_linked_issue_numbers_reraises_rate_limit() -> None:
    client = MagicMock()
    client.pulls.list_issues.side_effect = GitCodeAPIError(
        "too large",
        status_code=429,
    )

    try:
        _service(client).list_linked_issue_numbers(9)
        assert False, "expected GitCodeAPIError"
    except GitCodeAPIError as exc:
        assert exc.status_code == 429


def test_read_issue_link_observation_fetches_body_once() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = [MagicMock(number=20)]
    client.pulls.get.return_value = MagicMock(body="Related issue: [#19]\n", description="")

    links, body = _service(client).read_issue_link_observation(9)

    assert links.api_numbers == [20]
    assert "Related issue" in body
    client.pulls.get.assert_called_once()


def test_read_linked_issue_set_unions_api_and_body_managed() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = [MagicMock(number=20), MagicMock(number=21)]
    client.pulls.get.return_value = MagicMock(
        body=(
            "meta\n\n"
            "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n"
            "Related issue: [#19](https://gitcode.com/openJiuwen/test-sync/issues/19)\n"
        ),
        description="",
    )

    link_set = _service(client).read_linked_issue_set(9)

    assert link_set.api_numbers == [20, 21]
    assert link_set.body_managed_numbers == [20, 19]
    assert link_set.all_numbers == [20, 21, 19]
    assert link_set.api_only_numbers == [21]
    assert link_set.body_only_numbers == [19]


def test_read_linked_issue_set_keeps_api_when_body_fetch_fails() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = [MagicMock(number=20)]
    client.pulls.get.side_effect = GitCodeAPIError("missing", status_code=404)

    link_set = _service(client).read_linked_issue_set(9)

    assert link_set.api_numbers == [20]
    assert link_set.body_managed_numbers == []
    assert link_set.all_numbers == [20]


def test_ensure_related_issues_block_materializes_fence_and_strips_only_legacy() -> None:
    client = MagicMock()
    client.pulls.get.return_value = MagicMock(
        body=(
            "meta\n\n"
            "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n"
            "Fixes #18\n"
        ),
        description="",
    )
    mirror = _service(client)

    pairs, block_hash = mirror.ensure_related_issues_block(
        9,
        [(20, 200), (19, 190), (20, 200)],
        github_repo="gh/repo",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )

    expected_block = render_related_issues_block(
        side="gitcode",
        github_repo="gh/repo",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        pairs=[(19, 190), (20, 200)],
    )
    body = client.pulls.update.call_args.kwargs["body"]
    assert pairs == [(19, 190), (20, 200)]
    assert block_hash == related_issues_block_hash(expected_block)
    assert body.rstrip().endswith(MANAGED_BLOCK_END)
    assert "Related issue: [#20]" not in body
    assert "Fixes #18" in body
    assert "Fixes" not in expected_block
    assert "github.com" not in expected_block


def test_ensure_related_issues_block_removes_fence_when_pairs_empty() -> None:
    client = MagicMock()
    client.pulls.get.return_value = MagicMock(
        body=(
            "meta\n\n<!-- bot1-related-issues -->\nLinked Closing Issues:\n"
            "- stale\n<!-- /bot1-related-issues -->\n"
        ),
        description="",
    )

    result = _service(client).ensure_related_issues_block(
        9,
        [],
        github_repo="gh/repo",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )

    assert result == ([], None)
    assert "<!-- bot1-related-issues -->" not in client.pulls.update.call_args.kwargs["body"]


def test_ensure_related_issues_block_returns_none_when_empty_clear_fetch_fails() -> None:
    client = MagicMock()
    client.pulls.get.side_effect = GitCodeAPIError("boom", status_code=500)

    result = _service(client).ensure_related_issues_block(
        9,
        [],
        github_repo="gh/repo",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )

    assert result is None
    client.pulls.update.assert_not_called()


def test_create_mirror_pr_does_not_pass_issue_param() -> None:
    client = MagicMock()
    client.pulls.create.return_value = MagicMock(number=12)

    mirror = _service(client)
    number = mirror.create_mirror_pr(
        mirror_branch="github-pr-1",
        github_pr=1,
        head_repo="gh/repo",
        head_ref="feat",
        head_sha="abc1234deadbeef",
        base_repo="gh/repo",
        base_ref="main",
        base_sha="base",
        github_pr_title="t",
        github_pr_url="https://example",
        linked_gitcode_issues=[20],
    )

    assert number == 12
    kwargs = client.pulls.create.call_args.kwargs
    assert kwargs.get("issue") in (None, "")
    assert "Fixes #20" not in kwargs["body"]
    assert "gitcode.com/openJiuwen/test-sync/issues/20" not in kwargs["body"]
