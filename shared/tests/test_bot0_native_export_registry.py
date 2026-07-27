"""Tests for read-only Bot0 native_exports lookups."""

from __future__ import annotations

import json
from pathlib import Path

from shared.bot0_native_export_registry import (
    lookup_gitcode_pr_by_github,
    lookup_github_pr_by_gitcode,
)


def _write_state(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "native_exports": {
                    "openJiuwen/test-sync#46:abc": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "merge_request_id": 46,
                        "merge_commit_sha": "abc",
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr_number": 120,
                        "export_status": "merged",
                    },
                    "openJiuwen/test-sync#47:def": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "merge_request_id": 47,
                        "merge_commit_sha": "def",
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr_number": 121,
                        "export_status": "failed",
                    },
                    "openJiuwen/test-sync#48:ghi": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "merge_request_id": 48,
                        "merge_commit_sha": "ghi",
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr_number": None,
                        "export_status": "skipped_in_base",
                    },
                }
            }
        ),
        encoding="utf-8",
    )


def test_lookup_both_directions(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    _write_state(path)
    forward = lookup_github_pr_by_gitcode(
        path, gitcode_repo="openJiuwen/test-sync", gitcode_mr=46
    )
    assert forward is not None
    assert forward.github_pr == 120
    reverse = lookup_gitcode_pr_by_github(
        path, github_repo="openJiuwen-ai/test-sync", github_pr=120
    )
    assert reverse is not None
    assert reverse.gitcode_mr == 46


def test_skips_failed_and_missing_pr(tmp_path: Path) -> None:
    path = tmp_path / "bot0-state.json"
    _write_state(path)
    assert (
        lookup_github_pr_by_gitcode(
            path, gitcode_repo="openJiuwen/test-sync", gitcode_mr=47
        )
        is None
    )
    assert (
        lookup_github_pr_by_gitcode(
            path, gitcode_repo="openJiuwen/test-sync", gitcode_mr=48
        )
        is None
    )
