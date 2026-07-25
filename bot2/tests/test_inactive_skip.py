"""Terminal (merged/closed) PR skip cache for Bot2 active reconcile."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.state.store import StateStore
from shared.config.mirror_map import MirrorTarget
from shared.bot4_pr_sync import BOT4_META_START


def test_state_store_inactive_skip_roundtrip(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot2-state.json")
    key = StateStore.gitcode_pr_key("openJiuwen", "jiuwenswarm", 3649)
    assert store.is_inactive_skip(key) is False
    store.mark_inactive_skip(key, reason="merged", skipped_at="2026-07-25T00:00:00Z")
    assert store.is_inactive_skip(key) is True
    store.save()

    reloaded = StateStore(tmp_path / "bot2-state.json")
    assert reloaded.is_inactive_skip(key) is True
    assert reloaded.inactive_skip_reason(key) == "merged"


def test_active_scan_skips_cached_inactive_prs(tmp_path: Path) -> None:
    bot4 = tmp_path / "bot4.json"
    bot4.write_text(
        '{"mappings":{"a":{"gitcode_repo":"openJiuwen/jiuwenswarm","gitcode_mr":10,'
        '"github_repo":"o/r","github_pr":1},'
        '"b":{"gitcode_repo":"openJiuwen/jiuwenswarm","gitcode_mr":11,'
        '"github_repo":"o/r","github_pr":2}}}',
        encoding="utf-8",
    )
    store = StateStore(tmp_path / "bot2-state.json")
    store.mark_inactive_skip(
        StateStore.gitcode_pr_key("openJiuwen", "jiuwenswarm", 10),
        reason="merged",
        skipped_at="t",
    )
    target = MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="jiuwenswarm")
    scanner = GitCodeScanner(
        MagicMock(),
        target,
        bot4_state_file=bot4,
        is_inactive_skip=store.is_inactive_skip,
    )
    assert scanner._active_scan_pr_numbers() == [11]  # noqa: SLF001


def test_scan_marks_merged_before_branch_tip_and_skips() -> None:
    client = MagicMock()
    branch_client = MagicMock()
    marked: list[tuple[str, str]] = []

    body = (
        f"{BOT4_META_START}\n"
        "schema_version: 1\n"
        "source: gitcode\n"
        "gitcode_repo: openJiuwen/jiuwenswarm\n"
        "gitcode_mr: 99\n"
        "github_repo: openJiuwen-ai/jiuwenswarm\n"
        "github_pr: 1\n"
        "github_branch: sync/pr-99\n"
        "-->\n"
    )
    client.pulls.get.return_value = {
        "number": 99,
        "title": "x",
        "body": body,
        "state": "merged",
        "merged": True,
        "source_branch": "fix/never-lookup",
        "target_branch": "develop",
        "head_sha": "abc",
    }

    target = MirrorTarget(gitcode_owner="openJiuwen", gitcode_repo="jiuwenswarm")
    scanner = GitCodeScanner(
        client,
        target,
        branch_client=branch_client,
        mark_inactive_skip=lambda key, reason: marked.append((key, reason)),
    )
    snapshot = scanner._scan_pr_by_number(  # noqa: SLF001
        99,
        github_pr_open=lambda *_a: True,
        synced_comment_ids=lambda *_a: set(),
        require_ci_signal=True,
    )
    assert snapshot is None
    assert marked == [("openJiuwen/jiuwenswarm#99", "merged")]
    branch_client.branches.get.assert_not_called()
