from unittest.mock import MagicMock

import pytest
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot2_ci_writeback.cleanup import MirrorCleanupService, _is_branch_not_found
from shared.config.mirror_map import MirrorTarget


def _service() -> tuple[MirrorCleanupService, MagicMock]:
    client = MagicMock()
    target = MirrorTarget(gitcode_owner="org", gitcode_repo="mirror")
    return MirrorCleanupService(client, target), client


def test_close_pr_treats_already_closed_as_success() -> None:
    svc, client = _service()
    client.pulls.update.side_effect = GitCodeHTTPStatusError(
        '{"error_message":"The merge request cannot be closed, because the mr maybe is not in opened/locked state."}',
        status_code=400,
    )
    client.request.return_value = None

    assert svc.cleanup(
        gitcode_pr_number=10,
        github_pr=1,
        source_branch="github-pr-1-abc",
        close_pr=True,
    ) is True
    client.pulls.update.assert_called_once()


def test_delete_branch_tries_canonical_name_after_legacy_404() -> None:
    svc, client = _service()
    client.pulls.update.return_value = None
    client.request.side_effect = [
        GitCodeHTTPStatusError(
            '{"error_message":"github-pr-12-ebba2bf branch or tag not found"}',
            status_code=404,
        ),
        None,
    ]

    assert svc.cleanup(
        gitcode_pr_number=17,
        github_pr=12,
        source_branch="github-pr-12-ebba2bf",
        close_pr=True,
    ) is True
    assert client.request.call_count == 2


def test_delete_branch_all_missing_is_success() -> None:
    svc, client = _service()
    client.pulls.update.return_value = None
    client.request.side_effect = GitCodeHTTPStatusError(
        '{"error_message":"github-pr-12-ebba2bf branch or tag not found"}',
        status_code=404,
    )

    assert svc.cleanup(
        gitcode_pr_number=17,
        github_pr=12,
        source_branch="github-pr-12-ebba2bf",
        close_pr=False,
    ) is True
    assert client.request.call_count == 2


def test_is_branch_not_found_matches_json_message() -> None:
    exc = GitCodeHTTPStatusError(
        '{"error_message":"github-pr-12-ebba2bf branch or tag not found"}',
        status_code=404,
    )
    assert _is_branch_not_found(exc) is True


def test_close_pr_still_raises_unexpected_400() -> None:
    svc, client = _service()
    client.pulls.update.side_effect = GitCodeHTTPStatusError(
        '{"error_message":"invalid parameter"}',
        status_code=400,
    )

    with pytest.raises(GitCodeHTTPStatusError):
        svc.cleanup(
            gitcode_pr_number=10,
            github_pr=1,
            source_branch="github-pr-1-abc",
            close_pr=True,
        )


def test_delete_branch_403_forbidden_treated_as_already_gone() -> None:
    """GitCode often returns 403 instead of 404 when the branch is already deleted."""
    svc, client = _service()
    client.request.side_effect = GitCodeHTTPStatusError(
        '{"error_code":403,"error_message":"403 Forbidden - Unauthorized access"}',
        status_code=403,
    )

    assert svc.cleanup(
        gitcode_pr_number=58,
        github_pr=43,
        source_branch="github-pr-43",
        close_pr=False,
    ) is True
    assert client.request.call_count >= 1
    client.pulls.update.assert_not_called()


def test_close_pr_403_forbidden_treated_as_done() -> None:
    svc, client = _service()
    client.pulls.update.side_effect = GitCodeHTTPStatusError(
        '{"error_code":403,"error_message":"403 Forbidden - Unauthorized access"}',
        status_code=403,
    )
    client.request.side_effect = GitCodeHTTPStatusError(
        '{"error_message":"branch or tag not found"}',
        status_code=404,
    )

    assert svc.cleanup(
        gitcode_pr_number=58,
        github_pr=43,
        source_branch="github-pr-43",
        close_pr=True,
    ) is True
