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


def test_rewrite_strips_related_issues_fence() -> None:
    from shared.issue_links import NEUTRAL_FENCE_MARKERS, render_related_issues_block

    fence = render_related_issues_block(side="github", pairs=[(42, 18)])
    body = f"Human text about the change.\n\n{fence}"
    out = rewrite_github_pr_body_for_gitcode(
        body,
        github_repo="openJiuwen-ai/test-sync",
    )
    assert "Human text about the change." in out
    assert NEUTRAL_FENCE_MARKERS.start not in out
    assert "Fixes #42" not in out


def test_rewrite_maps_bot4_pr(tmp_path: Path) -> None:
    """Bot4-synced GitHub PRs are not in Bot1 state; read Bot4 mappings RO."""
    bot4 = tmp_path / "bot4-pr-state.json"
    bot4.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/test-sync#70": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 70,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 9,
                        "github_branch": "sync/pr-70",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    out = rewrite_github_pr_body_for_gitcode(
        "See [#9](https://github.com/openJiuwen-ai/test-sync/pull/9)",
        github_repo="openJiuwen-ai/test-sync",
        bot4_state_file=bot4,
    )
    assert out == "See [!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)"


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
    out = rewrite_github_pr_body_for_gitcode(
        "See [#120](https://github.com/openJiuwen-ai/test-sync/pull/120)",
        github_repo="openJiuwen-ai/test-sync",
        bot0_state_files=(bot0,),
    )
    assert out == "See [!46](https://gitcode.com/openJiuwen/test-sync/merge_requests/46)"


def test_rewrite_maps_bot0_from_studio_when_prod_misses(tmp_path: Path) -> None:
    prod = tmp_path / "bot0-prod.json"
    studio = tmp_path / "bot0-studio.json"
    prod.write_text(json.dumps({"native_exports": {}}), encoding="utf-8")
    studio.write_text(
        json.dumps(
            {
                "native_exports": {
                    "openJiuwen/test-sync#74:abc": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "merge_request_id": 74,
                        "merge_commit_sha": "abc",
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr_number": 200,
                        "export_status": "merged",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    out = rewrite_github_pr_body_for_gitcode(
        "See #200",
        github_repo="openJiuwen-ai/test-sync",
        bot0_state_files=(prod, studio),
    )
    assert out == "See [!74](https://gitcode.com/openJiuwen/test-sync/merge_requests/74)"


def test_rewrite_prefers_bot1_store_over_bot4(tmp_path: Path) -> None:
    from bot1_pr_mirror.models.state import MirrorSyncRecord
    from bot1_pr_mirror.state import JsonFileStateStore

    bot4 = tmp_path / "bot4-pr-state.json"
    bot4.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/test-sync#70": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_mr": 70,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_pr": 9,
                        "github_branch": "sync/pr-70",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    store = JsonFileStateStore(tmp_path / "bot1-state.json")
    store.upsert_sync(
        MirrorSyncRecord.from_dict(
            {
                "state_key": "openJiuwen-ai/test-sync#9",
                "github_repo": "openJiuwen-ai/test-sync",
                "github_pr": 9,
                "status": "active",
                "gitcode_owner": "openJiuwen",
                "gitcode_repo": "test-sync",
                "gitcode_pr_number": 55,
                "last_head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "mirror_branch": "mirror/pr-9",
                "base_branch": "main",
            }
        )
    )
    out = rewrite_github_pr_body_for_gitcode(
        "See #9",
        github_repo="openJiuwen-ai/test-sync",
        store=store,
        bot4_state_file=bot4,
    )
    assert out == "See [!55](https://gitcode.com/openJiuwen/test-sync/merge_requests/55)"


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


def test_rewrite_maps_bot3_issue_former_github_name(tmp_path: Path) -> None:
    state = tmp_path / "bot3-issue-state.json"
    state.write_text(
        json.dumps(
            {
                "issues": {
                    "gc/old#18": {
                        "gitcode_repo": "gc/old",
                        "gitcode_issue_number": 18,
                        "github_repo": "gh/old",
                        "github_issue_number": 42,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    out = rewrite_github_pr_body_for_gitcode(
        "Fixes #42",
        github_repo="gh/new",
        bot3_state_file=state,
        mirror_map=_renamed_map(),
    )
    assert out == "Fixes [#18](https://gitcode.com/gc/old/issues/18)"


def test_rewrite_maps_bot4_pr_former_github_name(tmp_path: Path) -> None:
    bot4 = tmp_path / "bot4-pr-state.json"
    bot4.write_text(
        json.dumps(
            {
                "mappings": {
                    "gc/old#70": {
                        "gitcode_repo": "gc/old",
                        "gitcode_mr": 70,
                        "github_repo": "gh/old",
                        "github_pr": 9,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    out = rewrite_github_pr_body_for_gitcode(
        "See [#9](https://github.com/gh/new/pull/9)",
        github_repo="gh/new",
        bot4_state_file=bot4,
        mirror_map=_renamed_map(),
    )
    assert out == "See [!70](https://gitcode.com/gc/old/merge_requests/70)"


def test_rewrite_maps_bot0_former_github_name(tmp_path: Path) -> None:
    bot0 = tmp_path / "bot0-state.json"
    bot0.write_text(
        json.dumps(
            {
                "native_exports": {
                    "gc/old#46:abc": {
                        "gitcode_repo": "gc/old",
                        "merge_request_id": 46,
                        "merge_commit_sha": "abc",
                        "github_repo": "gh/old",
                        "github_pr_number": 120,
                        "export_status": "merged",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    out = rewrite_github_pr_body_for_gitcode(
        "See #120",
        github_repo="gh/new",
        bot0_state_files=(bot0,),
        mirror_map=_renamed_map(),
    )
    assert out == "See [!46](https://gitcode.com/gc/old/merge_requests/46)"
