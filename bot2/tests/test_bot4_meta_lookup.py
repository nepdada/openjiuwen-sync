"""Tests for Bot2 Bot4 metadata PR mapping."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from bot2_ci_writeback.metadata import mirror_metadata_from_bot4, parse_bot4_sync_meta
from bot2_ci_writeback.processor import CIResultProcessor
from shared.bot4_pr_sync import format_bot4_meta
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def _renamed_map() -> MirrorMap:
    entries = {
        "openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync"),
    }
    return MirrorMap(
        entries=entries,
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw=(
                "openJiuwen-ai/old-sync=openJiuwen-ai/test-sync "
                "openJiuwen/old-sync=openJiuwen/test-sync"
            ),
        ),
    )


def test_parse_bot4_sync_meta() -> None:
    body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=11,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=22,
        github_branch="sync/pr-11",
    )
    meta = parse_bot4_sync_meta(f"hello\n\n{body}")
    assert meta is not None
    assert meta.gitcode_mr == 11
    assert meta.github_pr == 22


def test_mirror_metadata_from_bot4_uses_pull_head() -> None:
    body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=11,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=22,
        github_branch="sync/pr-11",
    )
    pull = {
        "head": {"sha": "abcdef0123456789abcdef0123456789abcdef01"},
        "target_branch": "develop",
    }
    meta = mirror_metadata_from_bot4(body, pull=pull)
    assert meta is not None
    assert meta.github_pr == 22
    assert meta.github_repo == "openJiuwen-ai/test-sync"
    assert meta.head_sha.startswith("abcdef01")
    assert meta.base_branch == "develop"


def test_processor_lookup_via_bot4_meta() -> None:
    config = MagicMock()
    config.bot1_state_file = None
    store = MagicMock()
    processor = CIResultProcessor(config, store, gitcode_client=MagicMock(), github_client=MagicMock())
    body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=33,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=44,
        github_branch="sync/pr-33",
    )
    processor._get_github = MagicMock(  # type: ignore[method-assign]
        return_value=MagicMock(get_pull_request=MagicMock(return_value={"body": body}))
    )
    target = MirrorTarget("openJiuwen", "test-sync")
    found = processor._lookup_gitcode_pr_via_bot4_meta(
        target,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=44,
    )
    assert found == 33


def test_processor_lookup_via_bot4_meta_former_github_name() -> None:
    config = MagicMock()
    config.bot1_state_file = None
    config.mirror_map = _renamed_map()
    store = MagicMock()
    processor = CIResultProcessor(
        config, store, gitcode_client=MagicMock(), github_client=MagicMock()
    )
    body = format_bot4_meta(
        gitcode_repo="openJiuwen/old-sync",
        gitcode_mr=33,
        github_repo="openJiuwen-ai/old-sync",
        github_pr=44,
        github_branch="sync/pr-33",
    )
    processor._get_github = MagicMock(  # type: ignore[method-assign]
        return_value=MagicMock(get_pull_request=MagicMock(return_value={"body": body}))
    )
    target = MirrorTarget("openJiuwen", "test-sync")
    found = processor._lookup_gitcode_pr_via_bot4_meta(
        target,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=44,
    )
    assert found == 33


def test_processor_lookup_via_bot4_state_former_names(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
        json.dumps(
            {
                "mappings": {
                    "openJiuwen/old-sync#33": {
                        "gitcode_repo": "openJiuwen/old-sync",
                        "gitcode_mr": 33,
                        "github_repo": "openJiuwen-ai/old-sync",
                        "github_pr": 44,
                        "github_branch": "sync/pr-33",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    config = MagicMock()
    config.bot1_state_file = None
    config.bot4_state_file = path
    config.mirror_map = _renamed_map()
    processor = CIResultProcessor(
        config, MagicMock(), gitcode_client=MagicMock(), github_client=MagicMock()
    )
    processor._scanner_for = MagicMock(  # type: ignore[method-assign]
        side_effect=AssertionError("registry should resolve without scanning")
    )
    target = MirrorTarget("openJiuwen", "test-sync")
    found = processor._lookup_gitcode_pr_for_github(
        target,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=44,
    )
    assert found == 33


def test_processor_snapshot_fallback_former_github_name() -> None:
    config = MagicMock()
    config.bot1_state_file = None
    config.bot4_state_file = None
    config.mirror_map = _renamed_map()
    processor = CIResultProcessor(
        config, MagicMock(), gitcode_client=MagicMock(), github_client=MagicMock()
    )
    # Branch-name probe (scan of MR #44) returns a MR whose head branch is NOT
    # the mirror branch for PR 44 — the probe must reject it and let the
    # registry fallback resolve the renamed mapping to MR 33.
    probe_snapshot = MagicMock()
    probe_snapshot.source_branch = "feature/renamed-not-mirror"
    probe_snapshot.metadata.github_repo = "openJiuwen-ai/test-sync"
    probe_snapshot.metadata.github_pr = 44
    fallback_snapshot = MagicMock()
    fallback_snapshot.metadata.github_repo = "openJiuwen-ai/old-sync"
    fallback_snapshot.metadata.github_pr = 44
    scanner = MagicMock()
    scanner.list_tracked_open_pr_numbers.return_value = [33]
    scanner.scan_pr.side_effect = lambda n: (
        probe_snapshot if n == 44 else fallback_snapshot
    )
    processor._scanner_for = MagicMock(return_value=scanner)  # type: ignore[method-assign]
    target = MirrorTarget("openJiuwen", "test-sync")
    found = processor._lookup_gitcode_pr_for_github(
        target,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=44,
    )
    assert found == 33
