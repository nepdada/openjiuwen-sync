"""Tests for Bot4 GitCode→GitHub PR body link rewrite."""

from __future__ import annotations

import json
from pathlib import Path

from bot4_pr_sync.body_rewrite import rewrite_gitcode_mr_body_for_github
from bot4_pr_sync.state import PrMapping, StateStore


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


def test_rewrite_maps_bot1_mirrored_pr(tmp_path: Path) -> None:
    """Bot1-mirrored GitCode MRs are not in Bot4 state; read Bot1 syncs RO."""
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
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
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    body = "See [!55](https://gitcode.com/openJiuwen/test-sync/merge_requests/55)"
    out = rewrite_gitcode_mr_body_for_github(
        body,
        github_repo="openJiuwen-ai/test-sync",
        bot1_state_file=bot1,
    )
    assert out == "See #9"


def test_rewrite_maps_bot4_merged_tombstone(tmp_path: Path) -> None:
    """Merged Bot4 mappings stay resolvable for GitCode→GitHub body rewrite."""
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=74,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=120,
            github_branch="sync/pr-74",
        )
    )
    assert store.tombstone_mapping("openJiuwen/test-sync", 74) is True
    body = "See [!74](https://gitcode.com/openJiuwen/test-sync/merge_requests/74)"
    out = rewrite_gitcode_mr_body_for_github(
        body,
        github_repo="openJiuwen-ai/test-sync",
        store=store,
    )
    assert out == "See #120"


def test_rewrite_ignores_bot4_mappings_outside_mirror_map(tmp_path: Path) -> None:
    from shared.config.mirror_map import MirrorMap, MirrorTarget

    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/jiuwenswarm",
            gitcode_mr=3563,
            github_repo="openJiuwen-ai/jiuwenswarm",
            github_pr=999,
            github_branch="sync/pr-3563",
        )
    )
    mirror = MirrorMap(
        entries={"openJiuwen-ai/agent-core": MirrorTarget("openJiuwen", "agent-core")},
    )
    body = "See [!3563](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/3563)"
    out = rewrite_gitcode_mr_body_for_github(
        body,
        github_repo="openJiuwen-ai/agent-core",
        store=store,
        mirror_map=mirror,
    )
    assert "#999" not in out
    assert "3563" in out


def test_rewrite_maps_bot0_native_export_pr(tmp_path: Path) -> None:
    bot0 = tmp_path / "bot0-state.json"
    bot0.write_text(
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
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    body = "See [!46](https://gitcode.com/openJiuwen/test-sync/merge_requests/46)"
    out = rewrite_gitcode_mr_body_for_github(
        body,
        github_repo="openJiuwen-ai/test-sync",
        bot0_state_file=bot0,
    )
    assert out == "See #120"


def test_rewrite_prefers_bot4_store_over_bot1(tmp_path: Path) -> None:
    bot1 = tmp_path / "bot1-state.json"
    bot1.write_text(
        json.dumps(
            {
                "syncs": {
                    "openJiuwen-ai/test-sync#9": {
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 9,
                        "status": "active",
                        "gitcode_owner": "openJiuwen",
                        "gitcode_repo": "test-sync",
                        "gitcode_pr_number": 70,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    store = StateStore(tmp_path / "bot4-pr-state.json")
    store.upsert_mapping(
        PrMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_mr=70,
            github_repo="openJiuwen-ai/test-sync",
            github_pr=88,
            github_branch="sync/pr-70",
        )
    )
    out = rewrite_gitcode_mr_body_for_github(
        "See [!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)",
        github_repo="openJiuwen-ai/test-sync",
        bot1_state_file=bot1,
        store=store,
    )
    assert out == "See #88"
