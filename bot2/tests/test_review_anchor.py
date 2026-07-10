from pathlib import Path

import httpx

from bot2_ci_writeback.models.ci_state import CIStatus
from bot2_ci_writeback.models.writeback import WritebackPayload
from bot2_ci_writeback.writeback.github_writeback import GitHubWritebackService
from bot2_ci_writeback.writeback.review_anchor import (
    commentable_lines_in_patch,
    is_unresolved_line_error,
    nearest_commentable_line,
)

PATCH = """@@ -3492,7 +3496,8 @@ async def _get_tool_cards(self, agent_id: str):
         self._video_tool_registered = False
         if self._video_model_config:
             try:
-                Runner.resource_mgr.add_tool(video_understanding)
+                if not Runner.resource_mgr.get_tool(video_understanding.card.id):
+                    Runner.resource_mgr.add_tool(video_understanding)
                 tool_cards.append(video_understanding.card)
                 self._video_tool_registered = True
             except Exception as exc:"""


def test_commentable_lines_in_patch_right_side() -> None:
    lines = commentable_lines_in_patch(PATCH, side="RIGHT")
    assert 3498 in lines
    assert 3500 in lines
    assert 3503 in lines
    assert 3514 not in lines


def test_nearest_commentable_line_maps_outside_hunk() -> None:
    assert nearest_commentable_line(PATCH, 3514, side="RIGHT") == 3503
    assert nearest_commentable_line(PATCH, 3500, side="RIGHT") == 3500


def test_is_unresolved_line_error() -> None:
    request = httpx.Request("POST", "https://api.github.com/repos/o/r/pulls/1/comments")
    exc = httpx.HTTPStatusError(
        "422",
        request=request,
        response=httpx.Response(
            422,
            request=request,
            json={
                "message": "Validation Failed",
                "errors": [
                    {
                        "resource": "PullRequestReviewComment",
                        "code": "custom",
                        "field": "pull_request_review_thread.line",
                        "message": "could not be resolved",
                    }
                ],
            },
        ),
    )
    assert is_unresolved_line_error(exc) is True


def test_writeback_remaps_review_line_on_unresolved_422() -> None:
    from unittest.mock import MagicMock

    client = MagicMock()
    request = httpx.Request(
        "POST",
        "https://api.github.com/repos/acme/demo/pulls/1/comments",
    )
    unresolved = httpx.HTTPStatusError(
        "422",
        request=request,
        response=httpx.Response(
            422,
            request=request,
            json={
                "message": "Validation Failed",
                "errors": [
                    {
                        "field": "pull_request_review_thread.line",
                        "message": "could not be resolved",
                    }
                ],
            },
        ),
    )
    client.get_pull_file_patch.return_value = PATCH
    client.create_pull_review_comment.side_effect = [unresolved, 99]
    client.add_labels.return_value = []

    service = GitHubWritebackService(client, retry_attempts=1)
    result = service.writeback(
        WritebackPayload(
            github_repo="acme/demo",
            github_pr=1,
            head_sha="abc1234567890abcdef1234567890abcdef12345678",
            status=CIStatus.UNKNOWN,
            comment_body="bot diff note",
            gitcode_comment_id="178963856",
            use_review_comment=True,
            review_path="jiuwenswarm/server/runtime/agent_adapter/interface_deep.py",
            review_line=3514,
            review_side="RIGHT",
        )
    )

    assert result.comment_kind == "review"
    assert result.comment_id == 99
    assert client.create_pull_review_comment.call_count == 2
    second = client.create_pull_review_comment.call_args_list[1].kwargs
    assert second["line"] == 3503
    client.create_pr_comment.assert_not_called()
