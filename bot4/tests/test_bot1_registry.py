"""Read-only Bot1 PR mapping lookups for Bot4."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.bot1_registry import lookup_github_pr_by_gitcode


def test_lookup_github_pr_by_gitcode(tmp_path: Path) -> None:
    path = tmp_path / "bot1-state.json"
    path.write_text(
        json.dumps(
            {
                "syncs": {
                    "openJiuwen-ai/test-sync#9": {
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 9,
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 55,
                    },
                    "openJiuwen-ai/test-sync#10": {
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 10,
                        "status": "cleaned",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 56,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    mapped = lookup_github_pr_by_gitcode(
        path, gitcode_repo="openJiuwen/test-sync", gitcode_mr=55
    )
    assert mapped is not None
    assert mapped.github_repo == "openJiuwen-ai/test-sync"
    assert mapped.github_pr == 9
    assert (
        lookup_github_pr_by_gitcode(
            path, gitcode_repo="openJiuwen/test-sync", gitcode_mr=56
        )
        is None
    )
