"""Tests for Bot4 GitCode→GitHub PR body link rewrite."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.body_rewrite import rewrite_gitcode_mr_body_for_github


def test_rewrite_maps_issue_and_neutralizes_unmapped(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    state.write_text(
        json.dumps(
            {
                "issues": {
                    "openJiuwen/test-sync#18": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_issue_number": 18,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_issue_number": 42,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    body = (
        "See [#18](https://gitcode.com/openJiuwen/test-sync/issues/18) "
        "and also #9 for context."
    )
    out = rewrite_gitcode_mr_body_for_github(
        body,
        github_repo="openJiuwen-ai/test-sync",
        bot3_state_file=state,
    )
    assert "#42" in out
    assert "#\u200b9" in out
    assert "[#18]" not in out
