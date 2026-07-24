"""Read-only Bot3 issue mapping lookups for Bot4."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.bot3_registry import (
    lookup_gitcode_issue_by_github,
    lookup_github_issue_by_gitcode,
)


def test_lookup_both_directions(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "openJiuwen/test-sync#20": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_issue_number": 20,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_issue_number": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    m = lookup_gitcode_issue_by_github(
        path, github_repo="openJiuwen-ai/test-sync", github_issue_number=10
    )
    assert m is not None
    assert m.gitcode_issue_number == 20
    m2 = lookup_github_issue_by_gitcode(
        path, gitcode_repo="openJiuwen/test-sync", gitcode_issue_number=20
    )
    assert m2.github_issue_number == 10
