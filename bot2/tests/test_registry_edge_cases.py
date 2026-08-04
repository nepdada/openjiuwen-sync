"""Edge-case coverage for Bot1/Bot4 registry helpers."""

from __future__ import annotations

import json
from pathlib import Path

from bot2_ci_writeback.bot1_registry import (
    find_gitcode_pr_for_github as bot1_find,
    load_bot1_last_head_sha,
    load_gitcode_pr_numbers as bot1_load,
)
from bot2_ci_writeback.bot4_registry import (
    _split_gitcode_repo,
    find_gitcode_pr_for_github as bot4_find,
    load_gitcode_pr_numbers as bot4_load,
)
from shared.config.mirror_map import MirrorTarget


def test_bot1_load_missing_and_invalid(tmp_path: Path) -> None:
    target = MirrorTarget("o", "r")
    assert bot1_load(tmp_path / "missing.json", target) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert bot1_load(bad, target) == []
    assert load_bot1_last_head_sha(tmp_path / "missing.json", target, 1) is None
    assert load_bot1_last_head_sha(bad, target, 1) is None


def test_bot1_load_filters_and_head_sha(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    path = tmp_path / "bot1.json"
    path.write_text(
        json.dumps(
            {
                "syncs": {
                    "a": "skip",
                    "b": {
                        "status": "closed",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 1,
                        "last_head_sha": "deadbeef",
                    },
                    "c": {
                        "status": "active",
                        "gitcode_owner": "other",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 2,
                    },
                    "d": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "other",
                        "gitcode_pr_number": 3,
                    },
                    "e": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": None,
                    },
                    "f": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": "nope",
                    },
                    "g": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 9,
                        "last_head_sha": "  abc123  ",
                    },
                    "h": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": "9",
                        "last_head_sha": "",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert bot1_load(path, target, quiet=True) == [9]
    assert bot1_load(path, target, active_only=False, quiet=True) == [1, 9]
    assert load_bot1_last_head_sha(path, target, 9) == "abc123"
    assert load_bot1_last_head_sha(path, target, 1) == "deadbeef"
    assert load_bot1_last_head_sha(path, target, 404) is None


def test_bot1_find_edge_cases(tmp_path: Path) -> None:
    path = tmp_path / "bot1.json"
    path.write_text(
        json.dumps(
            {
                "syncs": {
                    "a": "skip",
                    "b": {
                        "status": "closed",
                        "github_repo": "gh/repo",
                        "github_pr": 1,
                        "gitcode_owner": "o",
                        "gitcode_repo": "r",
                        "gitcode_pr_number": 1,
                    },
                    "c": {
                        "status": "active",
                        "github_repo": "gh/repo",
                        "github_pr": "bad",
                        "gitcode_owner": "o",
                        "gitcode_repo": "r",
                        "gitcode_pr_number": 2,
                    },
                    "d": {
                        "status": "active",
                        "github_repo": "gh/repo",
                        "github_pr": 7,
                        "gitcode_owner": "",
                        "gitcode_repo": "r",
                        "gitcode_pr_number": 3,
                    },
                    "e": {
                        "status": "active",
                        "github_repo": "gh/repo",
                        "github_pr": 7,
                        "gitcode_owner": "o1",
                        "gitcode_repo": "r1",
                        "gitcode_pr_number": "x",
                    },
                    "f": {
                        "status": "active",
                        "github_repo": "gh/repo",
                        "github_pr": 7,
                        "gitcode_owner": "o2",
                        "gitcode_repo": "r2",
                        "gitcode_pr_number": 22,
                    },
                    "g": {
                        "status": "active",
                        "github_repo": "gh/repo",
                        "github_pr": 7,
                        "gitcode_owner": "pref",
                        "gitcode_repo": "match",
                        "gitcode_pr_number": 33,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert bot1_find(tmp_path / "missing.json", github_repo="gh/repo", github_pr=7) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert bot1_find(bad, github_repo="gh/repo", github_pr=7) is None
    assert bot1_find(path, github_repo="gh/repo", github_pr="nope") is None  # type: ignore[arg-type]
    assert bot1_find(path, github_repo="gh/repo", github_pr=7) == ("o2", "r2", 22)
    preferred = MirrorTarget("pref", "match")
    assert bot1_find(
        path, github_repo="gh/repo", github_pr=7, preferred_target=preferred
    ) == ("pref", "match", 33)


def test_bot4_split_and_load_edge_cases(tmp_path: Path) -> None:
    assert _split_gitcode_repo("") is None
    assert _split_gitcode_repo("noslash") is None
    assert _split_gitcode_repo(" / ") is None
    assert _split_gitcode_repo("o/r") == ("o", "r")

    target = MirrorTarget("openJiuwen", "test-sync")
    assert bot4_load(tmp_path / "missing.json", target) == []
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert bot4_load(bad, target) == []

    path = tmp_path / "bot4.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "a": "skip",
                    "b": {"gitcode_repo": "noslash", "gitcode_mr": 1},
                    "c": {
                        "gitcode_repo": "other/test-sync",
                        "gitcode_mr": 2,
                        "github_repo": "gh/r",
                        "github_pr": 1,
                    },
                    "d": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": None,
                    },
                    "e": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": "bad",
                    },
                    "f": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 11,
                        "github_repo": "gh/r",
                        "github_pr": 22,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert bot4_load(path, target, quiet=True) == [11]


def test_bot4_find_edge_cases(tmp_path: Path) -> None:
    path = tmp_path / "bot4.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "a": "skip",
                    "b": {
                        "github_repo": "gh/r",
                        "github_pr": "bad",
                        "gitcode_repo": "o/r",
                        "gitcode_mr": 1,
                    },
                    "c": {
                        "github_repo": "gh/r",
                        "github_pr": 5,
                        "gitcode_repo": "noslash",
                        "gitcode_mr": 2,
                    },
                    "d": {
                        "github_repo": "gh/r",
                        "github_pr": 5,
                        "gitcode_repo": "o/r",
                        "gitcode_mr": None,
                    },
                    "e": {
                        "github_repo": "gh/r",
                        "github_pr": 5,
                        "gitcode_repo": "o/r",
                        "gitcode_mr": "x",
                    },
                    "f": {
                        "github_repo": "gh/r",
                        "github_pr": 5,
                        "gitcode_repo": "o1/r1",
                        "gitcode_mr": 10,
                    },
                    "g": {
                        "github_repo": "gh/r",
                        "github_pr": 5,
                        "gitcode_repo": "pref/match",
                        "gitcode_mr": 20,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    assert bot4_find(tmp_path / "missing.json", github_repo="gh/r", github_pr=5) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert bot4_find(bad, github_repo="gh/r", github_pr=5) is None
    assert bot4_find(path, github_repo="gh/r", github_pr="nope") is None  # type: ignore[arg-type]
    assert bot4_find(path, github_repo="gh/r", github_pr=5) == ("o1", "r1", 10)
    assert bot4_find(
        path,
        github_repo="gh/r",
        github_pr=5,
        preferred_target=MirrorTarget("pref", "match"),
    ) == ("pref", "match", 20)
