"""Tests for Bot1 GitHub→GitCode PR body link rewrite."""

from __future__ import annotations

import json
from pathlib import Path

from bot1_pr_mirror.body_rewrite import rewrite_github_pr_body_for_gitcode


def test_rewrite_maps_bot3_issue(tmp_path: Path) -> None:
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
    out = rewrite_github_pr_body_for_gitcode(
        "Fixes #42",
        github_repo="openJiuwen-ai/test-sync",
        bot3_state_file=state,
    )
    assert out == "Fixes [#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"


def test_rewrite_keeps_unmapped() -> None:
    assert (
        rewrite_github_pr_body_for_gitcode(
            "see #99",
            github_repo="openJiuwen-ai/test-sync",
            bot3_state_file=None,
        )
        == "see #99"
    )
