from pathlib import Path
from unittest.mock import MagicMock

import httpx

from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.writeback.comment import META_START
from bot2_ci_writeback.writeback.github_writeback import GitHubWritebackService

FIXTURE = Path(__file__).parent / "fixtures" / "gitcode_ci_comment.html"


def test_writeback_posts_review_comment_when_requested() -> None:
    client = MagicMock()
    client.create_pull_review_comment.return_value = 42
    client.add_labels.return_value = []

    service = GitHubWritebackService(client, retry_attempts=1)
    result = service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.UNKNOWN,
            comment_body="```suggestion\nreturn []\n```",
            gitcode_comment_id="99",
            use_review_comment=True,
            review_path="src/foo.py",
            review_line=10,
            review_commit_sha="abc1234567890abcdef1234567890abcdef12345678",
        )
    )

    client.create_pr_comment.assert_not_called()
    client.create_pull_review_comment.assert_called_once()
    kwargs = client.create_pull_review_comment.call_args.kwargs
    assert kwargs["commit_id"] == "abc1234567890abcdef1234567890abcdef12345678"
    assert result.comment_kind == "review"
    assert result.comment_id == 42


def test_writeback_falls_back_to_issue_comment_on_review_422() -> None:
    client = MagicMock()
    request = httpx.Request(
        "POST",
        "https://api.github.com/repos/acme/demo/pulls/1/comments",
    )
    review_error = httpx.HTTPStatusError(
        "422",
        request=request,
        response=httpx.Response(
            422,
            request=request,
            json={
                "message": "Validation Failed",
                "errors": [{"resource": "PullRequestReview", "code": "invalid"}],
            },
        ),
    )
    client.create_pull_review_comment.side_effect = review_error
    client.create_pr_comment.return_value = 77
    client.add_labels.return_value = []

    service = GitHubWritebackService(client, retry_attempts=1)
    result = service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.UNKNOWN,
            comment_body="diff note on missing line",
            gitcode_comment_id="178963856",
            use_review_comment=True,
            review_path="openjiuwen/foo.py",
            review_line=42,
            review_commit_sha="deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
        )
    )

    client.create_pull_review_comment.assert_called_once()
    client.create_pr_comment.assert_called_once()
    assert client.create_pr_comment.call_args.kwargs.get("in_reply_to") is None
    assert result.comment_kind == "issue"
    assert result.comment_id == 77


def test_writeback_falls_back_to_issue_reply_when_review_reply_422() -> None:
    client = MagicMock()
    request = httpx.Request(
        "POST",
        "https://api.github.com/repos/acme/demo/pulls/1/comments",
    )
    review_error = httpx.HTTPStatusError(
        "422",
        request=request,
        response=httpx.Response(422, request=request, json={"message": "Validation Failed"}),
    )
    client.create_pull_review_comment.side_effect = review_error
    client.create_pr_comment.return_value = 88
    client.add_labels.return_value = []

    service = GitHubWritebackService(client, retry_attempts=1)
    result = service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.UNKNOWN,
            comment_body="thread reply",
            gitcode_comment_id="178729877",
            use_review_comment=True,
            in_reply_to=9001,
            review_path="src/foo.py",
            review_line=10,
        )
    )

    assert client.create_pr_comment.call_args.kwargs["in_reply_to"] == 9001
    assert result.comment_kind == "issue"
    assert result.comment_id == 88


def test_writeback_posts_gitcode_comment_verbatim() -> None:
    client = MagicMock()
    client.create_pr_comment.return_value = 1
    client.add_labels.return_value = ["ci-pipeline-passed"]
    body = FIXTURE.read_text(encoding="utf-8")

    service = GitHubWritebackService(client, retry_attempts=1)
    service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.SUCCESSFUL,
            comment_body=body,
            gitcode_comment_id="14",
        )
    )

    posted = client.create_pr_comment.call_args.args[2]
    assert META_START in posted
    assert "head_sha: `abc1234567890abcdef1234567890abcdef12345678`" in posted
    assert body.strip() in posted


def test_writeback_removes_ci_running_on_terminal_status() -> None:
    client = MagicMock()
    client.create_pr_comment.return_value = 1
    client.add_labels.return_value = ["ci-pipeline-passed"]

    service = GitHubWritebackService(client, retry_attempts=1)
    service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.SUCCESSFUL,
            comment_body="ci html",
        )
    )

    assert client.remove_label.call_args_list == [
        (("acme/demo", 1, CIStatus.RUNNING.value),),
        (("acme/demo", 1, CIStatus.FAILED.value),),
    ]


def test_sync_labels_successful_clears_failed() -> None:
    client = MagicMock()
    client.add_labels.return_value = ["ci-pipeline-passed"]

    service = GitHubWritebackService(client, retry_attempts=1)
    applied = service.sync_labels(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=121,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.SUCCESSFUL,
            labels=("ci-pipeline-passed", "ci-pipeline-failed"),
        ),
        stale=False,
    )

    assert client.remove_label.call_args_list == [
        (("acme/demo", 121, CIStatus.RUNNING.value),),
        (("acme/demo", 121, CIStatus.FAILED.value),),
    ]
    client.add_labels.assert_called_once_with("acme/demo", 121, ["ci-pipeline-passed"])
    assert applied == ["ci-pipeline-passed"]


def test_sync_labels_failed_clears_successful() -> None:
    client = MagicMock()
    client.add_labels.return_value = ["ci-pipeline-failed"]

    service = GitHubWritebackService(client, retry_attempts=1)
    service.sync_labels(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=121,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.FAILED,
            labels=("ci-pipeline-failed",),
        ),
        stale=False,
    )

    assert client.remove_label.call_args_list == [
        (("acme/demo", 121, CIStatus.RUNNING.value),),
        (("acme/demo", 121, CIStatus.SUCCESSFUL.value),),
    ]
    client.add_labels.assert_called_once_with("acme/demo", 121, ["ci-pipeline-failed"])


def test_sync_labels_running_clears_terminal() -> None:
    client = MagicMock()
    client.add_labels.return_value = ["ci-pipeline-running"]

    service = GitHubWritebackService(client, retry_attempts=1)
    applied = service.sync_labels(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=121,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.RUNNING,
            labels=("ci-pipeline-running",),
        ),
        stale=False,
    )

    assert client.remove_label.call_args_list == [
        (("acme/demo", 121, CIStatus.SUCCESSFUL.value),),
        (("acme/demo", 121, CIStatus.FAILED.value),),
    ]
    client.add_labels.assert_called_once_with("acme/demo", 121, ["ci-pipeline-running"])
    assert applied == ["ci-pipeline-running"]


def test_stale_writeback_skips_label_changes() -> None:
    client = MagicMock()
    client.create_pr_comment.return_value = 1

    service = GitHubWritebackService(client, retry_attempts=1)
    service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.SUCCESSFUL,
            comment_body="ci html",
            stale=True,
        )
    )

    client.remove_label.assert_not_called()
    client.add_labels.assert_not_called()


def test_align_labels_adds_missing_and_removes_stale() -> None:
    client = MagicMock()
    client.list_labels.return_value = ["old-label", "kept-label"]
    client.add_labels.return_value = ["new-label", "ci-pipeline-passed"]

    service = GitHubWritebackService(client, retry_attempts=1)
    applied = service.align_labels(
        github_repo="acme/demo",
        github_pr=121,
        desired=("kept-label", "new-label", "ci-pipeline-passed"),
    )

    removed = [c.args[2] for c in client.remove_label.call_args_list]
    assert removed == ["old-label"]
    client.add_labels.assert_called_once_with(
        "acme/demo", 121, ["new-label", "ci-pipeline-passed"]
    )
    assert applied == ["new-label", "ci-pipeline-passed"]


def test_align_labels_non_ci_labels_no_whitelist() -> None:
    """任意 GitCode 标签都同步，不再限制 ci-pipeline-* 白名单。"""
    client = MagicMock()
    client.list_labels.return_value = []
    client.add_labels.return_value = ["priority/high", "type/bug", "area/ci"]

    service = GitHubWritebackService(client, retry_attempts=1)
    applied = service.align_labels(
        github_repo="acme/demo",
        github_pr=121,
        desired=("priority/high", "type/bug", "area/ci"),
    )

    client.remove_label.assert_not_called()
    client.add_labels.assert_called_once_with(
        "acme/demo", 121, ["priority/high", "type/bug", "area/ci"]
    )
    assert applied == ["priority/high", "type/bug", "area/ci"]


def test_align_labels_terminal_exclusivity_kept() -> None:
    """CI 状态标签互斥语义保留：终态只保留解析出的那一个。"""
    client = MagicMock()
    client.list_labels.return_value = ["ci-pipeline-running"]
    client.add_labels.return_value = ["ci-pipeline-failed"]

    service = GitHubWritebackService(client, retry_attempts=1)
    service.align_labels(
        github_repo="acme/demo",
        github_pr=121,
        desired=("ci-pipeline-failed", "ci-pipeline-running", "stat/x"),
    )

    removed = [c.args[2] for c in client.remove_label.call_args_list]
    assert removed == ["ci-pipeline-running"]
    client.add_labels.assert_called_once_with(
        "acme/demo", 121, ["stat/x", "ci-pipeline-failed"]
    )


def test_align_labels_noop_when_already_aligned() -> None:
    client = MagicMock()
    client.list_labels.return_value = ["a", "b"]

    service = GitHubWritebackService(client, retry_attempts=1)
    applied = service.align_labels(
        github_repo="acme/demo",
        github_pr=121,
        desired=("b", "a"),
    )

    client.remove_label.assert_not_called()
    client.add_labels.assert_not_called()
    assert applied == []
