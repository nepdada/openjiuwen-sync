from bot2_ci_writeback.models.ci_state import CIResult, CIStatus
from bot2_ci_writeback.scanner.ci_comment import GitCodeComment
from bot2_ci_writeback.scanner.review_comment import (
    has_suggestion_markup,
    is_review_comment_target,
    parse_review_anchor,
    should_use_github_review_comment,
)


def test_parse_review_anchor_from_v5_position() -> None:
    anchor = parse_review_anchor(
        position={
            "head_sha": "7aede54c55e5d03c4ccf193c120bf565c7e541d9",
            "new_path": "openjiuwen/core/context_engine/processor/offloader/tool_result_window_processor.py",
            "new_line": 131,
        }
    )
    assert anchor is not None
    assert anchor.file_path.endswith("tool_result_window_processor.py")
    assert anchor.line == 131
    assert anchor.commit_sha.startswith("7aede54")


def test_is_review_comment_target_requires_path_line_and_suggestion() -> None:
    body = "Please fix\n```suggestion\nreturn []\n```"
    comment = GitCodeComment(
        comment_id="1",
        body=body,
        file_path="src/foo.py",
        line=10,
        has_suggestion=True,
    )
    assert is_review_comment_target(comment) is True

    missing_suggestion = GitCodeComment(
        comment_id="2",
        body="plain review note",
        file_path="src/foo.py",
        line=10,
        has_suggestion=False,
    )
    assert is_review_comment_target(missing_suggestion) is False


def test_is_review_comment_target_accepts_diff_note_without_suggestion() -> None:
    comment = GitCodeComment(
        comment_id="178700992",
        body="ReActAgent 并行执行工具后...",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        note_type="diff_comment",
        source="pulls:diff_comment",
    )
    assert is_review_comment_target(comment) is True

    v4_reply = GitCodeComment(
        comment_id="178729877",
        body="这两个工具本身不应该并行跑",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        note_type="DiffNote",
        source="discussions-v4",
        parent_comment_id="178700992",
        is_reply=True,
    )
    assert is_review_comment_target(v4_reply) is True
    assert should_use_github_review_comment(v4_reply, parent_is_review=True) is True


def test_should_use_review_honors_ci_result_flag_without_note_type() -> None:
    parent = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="root diff note",
        gitcode_comment_id="178700992",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        use_review_comment=True,
    )
    assert should_use_github_review_comment(parent, parent_is_review=False) is True

    reply = CIResult(
        status=CIStatus.UNKNOWN,
        comment_body="reply",
        gitcode_comment_id="178729877",
        parent_gitcode_comment_id="178700992",
        file_path="openjiuwen/harness/subagents/browser_agent.py",
        line=274,
        use_review_comment=False,
    )
    assert should_use_github_review_comment(reply, parent_is_review=False) is False
    assert should_use_github_review_comment(reply, parent_is_review=True) is True


def test_should_use_review_for_thread_reply_when_parent_is_review() -> None:
    reply = GitCodeComment(
        comment_id="2",
        body="This is intended behavior",
        parent_comment_id="1",
        is_reply=True,
    )
    assert should_use_github_review_comment(reply, parent_is_review=True) is True
    assert should_use_github_review_comment(reply, parent_is_review=False) is False


def test_has_suggestion_markup_detects_fence() -> None:
    assert has_suggestion_markup("```suggestion\nx = 1\n```") is True
    assert has_suggestion_markup("```python\nx = 1\n```") is False
