"""Tests for GitCode MR issue-link helper."""

from __future__ import annotations

from unittest.mock import MagicMock

from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService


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


def test_ensure_issue_links_writes_labeled_markdown_without_api() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = []
    client.pulls.get.return_value = MagicMock(body="meta only", description="meta only")

    mirror = _service(client)
    linked = mirror.ensure_issue_links(9, [20, 20])

    assert linked == [20]
    client.pulls._request.assert_not_called()
    client.pulls.update.assert_called_once()
    body = client.pulls.update.call_args.kwargs["body"]
    assert "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)" in body
    assert "Fixes #20" not in body


def test_ensure_issue_links_skips_body_when_already_linked() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = [MagicMock(number=20)]
    client.pulls.get.return_value = MagicMock(
        body="Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n",
        description="",
    )

    mirror = _service(client)
    linked = mirror.ensure_issue_links(9, [20])

    assert linked == [20]
    client.pulls.update.assert_not_called()


def test_ensure_issue_links_removes_unwanted_related_lines() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = []
    client.pulls.get.return_value = MagicMock(
        body=(
            "meta\n\n"
            "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n"
            "Related issue: [#19](https://gitcode.com/openJiuwen/test-sync/issues/19)\n"
        ),
        description="",
    )

    mirror = _service(client)
    linked = mirror.ensure_issue_links(9, [19])

    assert linked == [19]
    client.pulls.update.assert_called_once()
    body = client.pulls.update.call_args.kwargs["body"]
    assert "issues/20" not in body
    assert "Related issue: [#19]" in body


def test_ensure_issue_links_clears_all_when_wanted_empty() -> None:
    client = MagicMock()
    client.pulls.list_issues.return_value = []
    client.pulls.get.return_value = MagicMock(
        body="Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n",
        description="",
    )

    mirror = _service(client)
    linked = mirror.ensure_issue_links(9, [])

    assert linked == []
    client.pulls.update.assert_called_once()
    body = client.pulls.update.call_args.kwargs["body"]
    assert "issues/20" not in body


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
