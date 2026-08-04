from unittest.mock import MagicMock

from bot2_ci_writeback.comment_sync_probe import (
    _build_all_ci_results,
    classify_comments,
)
from bot2_ci_writeback.scanner.ci_comment import (
    SYNC_MODE_ALLOWLIST,
    SYNC_MODE_DENYLIST,
    GitCodeComment,
    comment_sync_decision,
    denylist_block_reason,
)


def test_denylist_block_reason_snippets() -> None:
    assert denylist_block_reason("/lgtm") == "denylist_command_only"
    assert denylist_block_reason("ci-pipeline") == "denylist_command_only"
    assert denylist_block_reason("ci-pipeline-enterprise") == "denylist_command_only"
    assert denylist_block_reason("欢迎来到 openJiuwen 社区") == "denylist_snippet:欢迎来到"
    assert (
        denylist_block_reason(
            'PR Merge Failed\n\nreason: {"message":"The MR can not be merged, '
            'because of CodeReview discussion not resolved"}'
        )
        == "denylist_snippet:pr merge failed"
    )
    assert (
        denylist_block_reason(
            "The pipeline(pipeline number:3931) is running. Please wait a moment..."
        )
        == "denylist_snippet:the pipeline(pipeline number:"
    )
    assert denylist_block_reason("普通讨论") is None


def test_comment_sync_decision_denylist() -> None:
    human = GitCodeComment(comment_id="1", body="请补充单测")
    sync, reason = comment_sync_decision(human, mode=SYNC_MODE_DENYLIST)
    assert sync is True
    assert reason == "sync_denylist"

    cmd = GitCodeComment(comment_id="2", body="/lgtm")
    sync, reason = comment_sync_decision(cmd, mode=SYNC_MODE_DENYLIST)
    assert sync is False
    assert reason == "denylist_command_only"


def test_classify_comments_marks_already_synced() -> None:
    comments = [
        GitCodeComment(
            comment_id="10",
            body="讨论",
            created_at="2026-01-01T00:00:00Z",
            parent_comment_id="9",
            is_reply=True,
        ),
        GitCodeComment(comment_id="11", body="/check-pr", created_at="2026-01-02T00:00:00Z"),
    ]
    rows = classify_comments(comments, mode=SYNC_MODE_DENYLIST, synced_ids={"10"})
    by_id = {row.comment_id: row for row in rows}
    assert by_id["10"].action == "sync"
    assert by_id["10"].already_synced is True
    assert by_id["10"].would_write is False
    assert by_id["10"].parent_comment_id == "9"
    assert by_id["10"].is_reply is True
    assert by_id["11"].action == "skip"
    assert by_id["11"].reason == "denylist_command_only"


def test_classify_comments_force_marks_already_synced_as_would_write() -> None:
    comments = [GitCodeComment(comment_id="10", body="讨论")]
    rows = classify_comments(comments, mode=SYNC_MODE_DENYLIST, synced_ids={"10"}, force=True)
    assert rows[0].already_synced is True
    assert rows[0].would_write is True


def test_build_all_ci_results_orders_parents_before_replies() -> None:
    scanner = MagicMock()
    scanner._comment_to_ci_result.side_effect = lambda **kwargs: MagicMock(
        gitcode_comment_id=kwargs["comment"].comment_id,
    )
    comments = [
        GitCodeComment(
            comment_id="2",
            body="reply",
            parent_comment_id="1",
            is_reply=True,
            created_at="2026-01-02T00:00:00Z",
        ),
        GitCodeComment(comment_id="1", body="root", created_at="2026-01-01T00:00:00Z"),
        GitCodeComment(comment_id="3", body="/lgtm", created_at="2026-01-03T00:00:00Z"),
    ]
    results, skipped = _build_all_ci_results(
        scanner,
        pr_number=1854,
        labels=[],
        comments=comments,
        synced_ids=set(),
        mode=SYNC_MODE_DENYLIST,
        force=False,
    )
    assert [item.gitcode_comment_id for item in results] == ["1", "2"]
    assert skipped == []
    assert scanner._comment_to_ci_result.call_count == 2


def test_comment_sync_decision_allowlist_blocks_human() -> None:
    human = GitCodeComment(comment_id="1", body="请补充单测")
    sync, reason = comment_sync_decision(human, mode=SYNC_MODE_ALLOWLIST)
    assert sync is False
    assert reason == "allowlist_not_ci_output"
