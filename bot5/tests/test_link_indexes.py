"""Unit tests for Bot1/Bot3/Bot4 read-only state indexes."""

from __future__ import annotations

import json
from pathlib import Path

from bot5_release_sync.link_indexes import Bot1PrIndex, Bot3IssueIndex, Bot4PrIndex


def test_bot3_index_none_path_returns_none() -> None:
    assert Bot3IssueIndex(None).lookup("gc/r", 1) is None


def test_bot3_index_loads_and_caches(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "gc/r#1": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": 1,
                        "github_repo": "gh/r",
                        "github_issue_number": 10,
                    },
                    "bad": "skip-me",
                    "skip-num": {
                        "gitcode_repo": "gc/r",
                        "gitcode_issue_number": "x",
                        "github_repo": "gh/r",
                        "github_issue_number": 2,
                    },
                    "skip-empty": {
                        "gitcode_repo": "",
                        "gitcode_issue_number": 3,
                        "github_repo": "gh/r",
                        "github_issue_number": 3,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot3IssueIndex(path)
    mapped = index.lookup("gc/r", 1)
    assert mapped is not None
    assert mapped.github_repo == "gh/r"
    assert mapped.github_issue_number == 10
    # Cached mtime path.
    assert index.lookup("gc/r", 1) is not None
    assert index.lookup("gc/r", 99) is None


def test_bot3_index_missing_and_corrupt(tmp_path: Path) -> None:
    missing = Bot3IssueIndex(tmp_path / "nope.json")
    assert missing.lookup("gc/r", 1) is None

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert Bot3IssueIndex(bad).lookup("gc/r", 1) is None


def test_bot1_index_active_syncs_only(tmp_path: Path) -> None:
    path = tmp_path / "bot1-state.json"
    path.write_text(
        json.dumps(
            {
                "syncs": {
                    "gh/r#7": {
                        "status": "active",
                        "github_repo": "gh/r",
                        "github_pr": 7,
                        "gitcode_owner": "gc",
                        "gitcode_repo": "r",
                        "gitcode_pr_number": 42,
                    },
                    "gh/r#8": {
                        "status": "cleaned",
                        "github_repo": "gh/r",
                        "github_pr": 8,
                        "gitcode_owner": "gc",
                        "gitcode_repo": "r",
                        "gitcode_pr_number": 43,
                    },
                    "bad": {"status": "active"},
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot1PrIndex(path)
    assert Bot1PrIndex(None).lookup_by_gitcode("gc/r", 42) is None
    mapped = index.lookup_by_gitcode("gc/r", 42)
    assert mapped is not None
    assert mapped.github_repo == "gh/r"
    assert mapped.github_pr == 7
    assert index.lookup_by_gitcode("gc/r", 43) is None
    # Cache hit.
    assert index.lookup_by_gitcode("gc/r", 42) is not None


def test_bot1_index_missing_and_corrupt(tmp_path: Path) -> None:
    assert Bot1PrIndex(tmp_path / "missing.json").lookup_by_gitcode("gc/r", 1) is None
    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    assert Bot1PrIndex(bad).lookup_by_gitcode("gc/r", 1) is None


def test_bot4_index_loads_mappings(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "gc/r#9": {
                        "gitcode_repo": "gc/r",
                        "gitcode_mr": 9,
                        "github_repo": "gh/r",
                        "github_pr": 90,
                    },
                    "no-slash": {
                        "gitcode_repo": "noslash",
                        "gitcode_mr": 1,
                        "github_repo": "gh/r",
                        "github_pr": 2,
                    },
                    "bad": "x",
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot4PrIndex(path)
    assert Bot4PrIndex(None).lookup("gc/r", 9) is None
    mapped = index.lookup("gc/r", 9)
    assert mapped is not None
    assert mapped.github_repo == "gh/r"
    assert mapped.github_pr == 90
    assert index.lookup("noslash", 1) is None
    assert index.lookup("gc/r", 9) is not None


def test_bot4_index_missing_and_corrupt(tmp_path: Path) -> None:
    assert Bot4PrIndex(tmp_path / "missing.json").lookup("gc/r", 1) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert Bot4PrIndex(bad).lookup("gc/r", 1) is None


def _renamed_map():
    from shared.config.mirror_map import MirrorMap, MirrorTarget
    from shared.config.repo_aliases import build_repo_aliases

    entries = {
        "gh/new": MirrorTarget("gc", "new"),
        "gh/other": MirrorTarget("gc", "other"),
    }
    return MirrorMap(
        entries=entries,
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw="gh/old=gh/new gc/old=gc/new",
        ),
    )


def test_bot3_index_lookup_former_gitcode_name(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "gc/old#1": {
                        "gitcode_repo": "gc/old",
                        "gitcode_issue_number": 1,
                        "github_repo": "gh/old",
                        "github_issue_number": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot3IssueIndex(path, mirror_map=_renamed_map())
    mapped = index.lookup("gc/new", 1)
    assert mapped is not None
    assert mapped.github_repo == "gh/new"
    assert mapped.github_issue_number == 10
    assert Bot3IssueIndex(path).lookup("gc/new", 1) is None


def test_bot1_index_lookup_former_gitcode_name(tmp_path: Path) -> None:
    path = tmp_path / "bot1-state.json"
    path.write_text(
        json.dumps(
            {
                "syncs": {
                    "gh/old#7": {
                        "status": "active",
                        "github_repo": "gh/old",
                        "github_pr": 7,
                        "gitcode_owner": "gc",
                        "gitcode_repo": "old",
                        "gitcode_pr_number": 42,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot1PrIndex(path, mirror_map=_renamed_map())
    mapped = index.lookup_by_gitcode("gc/new", 42)
    assert mapped is not None
    assert mapped.github_repo == "gh/new"
    assert mapped.github_pr == 7


def test_bot4_index_lookup_former_gitcode_name(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "gc/old#9": {
                        "gitcode_repo": "gc/old",
                        "gitcode_mr": 9,
                        "github_repo": "gh/old",
                        "github_pr": 90,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    index = Bot4PrIndex(path, mirror_map=_renamed_map())
    mapped = index.lookup("gc/new", 9)
    assert mapped is not None
    assert mapped.github_repo == "gh/new"
    assert mapped.github_pr == 90
