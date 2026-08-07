"""Tests for Bot2 reading Bot4 state mappings."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.bot4_registry import (
    find_gitcode_pr_for_github,
    load_gitcode_pr_numbers,
)
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from shared.config.mirror_map import MirrorTarget


def _write_bot4_state(path: Path, mappings: dict) -> None:
    path.write_text(json.dumps({"mappings": mappings}), encoding="utf-8")


def test_load_gitcode_pr_numbers_from_bot4_state(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    path = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        path,
        {
            "openJiuwen/test-sync#11": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 11,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 22,
                "github_branch": "sync/pr-11",
            },
            "openJiuwen/other#3": {
                "gitcode_repo": "openJiuwen/other",
                "gitcode_mr": 3,
                "github_repo": "openJiuwen-ai/other",
                "github_pr": 4,
                "github_branch": "sync/pr-3",
            },
        },
    )
    assert load_gitcode_pr_numbers(path, target) == [11]


def test_load_gitcode_pr_numbers_backport_only_and_active(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    path = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        path,
        {
            "openJiuwen/test-sync#11": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 11,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 22,
                "github_branch": "sync/pr-11",
                "backport_pr": True,
                "status": "active",
            },
            "openJiuwen/test-sync#12": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 12,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 23,
                "github_branch": "sync/pr-12",
                "backport_pr": False,
            },
            "openJiuwen/test-sync#13": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 13,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 24,
                "github_branch": "sync/pr-13",
                "backport_pr": True,
                "status": "merged",
            },
        },
    )
    assert load_gitcode_pr_numbers(path, target, backport_only=True) == [11, 13]
    assert load_gitcode_pr_numbers(
        path, target, backport_only=True, active_only=True
    ) == [11]


def test_list_cla_flip_pr_numbers_merges_bot1_and_bot4_backport(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
        json.dumps(
            {
                "syncs": {
                    "org/repo#1": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 7,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#11": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 11,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 22,
                "github_branch": "sync/pr-11",
                "backport_pr": True,
            },
            "openJiuwen/test-sync#12": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 12,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 23,
                "github_branch": "sync/pr-12",
                "backport_pr": False,
            },
        },
    )
    scanner = GitCodeScanner(
        MagicMock(),
        target,
        bot1_state_file=bot1,
        bot4_state_file=bot4,
    )
    assert scanner.list_tracked_open_pr_numbers() == [7]
    assert scanner.list_cla_flip_pr_numbers() == [7, 11]


def test_find_gitcode_pr_for_github_from_bot4_state(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        path,
        {
            "openJiuwen/test-sync#11": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 11,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 22,
                "github_branch": "sync/pr-11",
            }
        },
    )
    found = find_gitcode_pr_for_github(
        path,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=22,
    )
    assert found == ("openJiuwen", "test-sync", 11)


def test_active_scan_merges_bot1_and_bot4_state(tmp_path: Path) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
        json.dumps(
            {
                "syncs": {
                    "org/repo#1": {
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 7,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    bot4 = tmp_path / "bot4-pr-state.json"
    _write_bot4_state(
        bot4,
        {
            "openJiuwen/test-sync#11": {
                "gitcode_repo": "openJiuwen/test-sync",
                "gitcode_mr": 11,
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 22,
                "github_branch": "sync/pr-11",
            }
        },
    )
    scanner = GitCodeScanner(
        MagicMock(),
        target,
        bot1_state_file=bot1,
        bot4_state_file=bot4,
    )
    assert scanner._active_scan_pr_numbers() == [7, 11]


def test_active_scan_skips_open_fallback_when_only_bot4_configured(
    tmp_path: Path,
) -> None:
    target = MirrorTarget("openJiuwen", "test-sync")
    missing = tmp_path / "missing-bot4-pr-state.json"
    client = MagicMock()
    scanner = GitCodeScanner(client, target, bot4_state_file=missing)
    assert scanner._active_scan_pr_numbers() == []
    client.pulls.list.assert_not_called()
