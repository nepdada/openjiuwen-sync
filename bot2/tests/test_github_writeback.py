from pathlib import Path
from unittest.mock import MagicMock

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
    assert result.comment_kind == "review"
    assert result.comment_id == 42


def test_writeback_posts_gitcode_comment_verbatim() -> None:
    client = MagicMock()
    client.create_pr_comment.return_value = 1
    client.add_labels.return_value = ["ci-successful"]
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
    client.add_labels.return_value = ["ci-successful"]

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

    client.remove_label.assert_called_once_with("acme/demo", 1, CIStatus.RUNNING.value)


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
