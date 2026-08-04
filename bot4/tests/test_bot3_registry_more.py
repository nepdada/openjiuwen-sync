"""Additional bot3_registry edge cases."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.bot3_registry import (
    lookup_gitcode_issue_by_github,
    lookup_github_issue_by_gitcode,
)


def test_missing_and_invalid_files(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"
    assert (
        lookup_gitcode_issue_by_github(missing, github_repo="a/b", github_issue_number=1)
        is None
    )

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert (
        lookup_github_issue_by_gitcode(bad, gitcode_repo="a/b", gitcode_issue_number=1)
        is None
    )

    not_dict = tmp_path / "list.json"
    not_dict.write_text("[]", encoding="utf-8")
    assert (
        lookup_gitcode_issue_by_github(not_dict, github_repo="a/b", github_issue_number=1)
        is None
    )

    bad_issues = tmp_path / "bad-issues.json"
    bad_issues.write_text(json.dumps({"issues": []}), encoding="utf-8")
    assert (
        lookup_gitcode_issue_by_github(
            bad_issues, github_repo="a/b", github_issue_number=1
        )
        is None
    )


def test_index_and_scan_fallbacks(tmp_path: Path) -> None:
    path = tmp_path / "bot3.json"
    path.write_text(
        json.dumps(
            {
                "github_issue_index": {"gh/r#5": "gc/r#9"},
                "issues": {
                    "gc/r#9": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 9,
                        "github_repo": "gh/r",
                        "github_issue_number": 5,
                    },
                    "other": "skip",
                    "scan": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 8,
                        "github_repo": "gh/r",
                        "github_issue_number": 4,
                    },
                    "badmap": {
                        "gitcode_repo": "",
                        "gitcode_issue_number": 1,
                        "github_repo": "gh/r",
                        "github_issue_number": 1,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    m = lookup_gitcode_issue_by_github(path, github_repo="gh/r", github_issue_number=5)
    assert m is not None and m.gitcode_issue_number == 9

    m2 = lookup_gitcode_issue_by_github(path, github_repo="gh/r", github_issue_number=4)
    assert m2 is not None and m2.gitcode_issue_number == 8

    assert (
        lookup_gitcode_issue_by_github(path, github_repo="", github_issue_number=1)
        is None
    )
    assert (
        lookup_github_issue_by_gitcode(path, gitcode_repo="gc/r", gitcode_issue_number=9)
        is not None
    )
    # non-keyed scan for gitcode lookup
    path2 = tmp_path / "bot3b.json"
    path2.write_text(
        json.dumps(
            {
                "issues": {
                    "weird": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 3,
                        "github_repo": "gh/r",
                        "github_issue_number": 30,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    m3 = lookup_github_issue_by_gitcode(
        path2, gitcode_repo="gc/r", gitcode_issue_number=3
    )
    assert m3 is not None and m3.github_issue_number == 30
    assert (
        lookup_github_issue_by_gitcode(
            path2, gitcode_repo="gc/r", gitcode_issue_number=99
        )
        is None
    )
