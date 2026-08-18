"""Bot2 canonicalizes former GitHub repo names found in MR-body metadata."""

from __future__ import annotations

from bot2_ci_writeback.metadata import (
    MirrorMetadata,
    canonicalize_meta_github_repo,
    parse_mirror_body,
)
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def _renamed_map() -> MirrorMap:
    entries = {
        "openJiuwen-ai/test-sync2": MirrorTarget("openJiuwen", "test-sync2"),
    }
    return MirrorMap(
        entries=entries,
        aliases=build_repo_aliases(
            entries=entries,
            default=None,
            raw=(
                "openJiuwen-ai/test-sync=openJiuwen-ai/test-sync2 "
                "openJiuwen/test-sync=openJiuwen/test-sync2"
            ),
        ),
    )


def _meta(github_repo: str) -> MirrorMetadata:
    return MirrorMetadata(
        github_pr=116,
        github_repo=github_repo,
        head_sha="19b5d1dfa5bc2a7c0b954c95fb952fd8e46e99a8",
        base_branch="main",
    )


def test_stale_body_repo_is_rewritten_to_canonical() -> None:
    meta = canonicalize_meta_github_repo(
        _meta("openJiuwen-ai/test-sync"), _renamed_map()
    )
    assert meta.github_repo == "openJiuwen-ai/test-sync2"
    assert meta.github_pr == 116
    assert meta.head_sha == "19b5d1dfa5bc2a7c0b954c95fb952fd8e46e99a8"


def test_canonical_body_repo_is_untouched() -> None:
    original = _meta("openJiuwen-ai/test-sync2")
    assert canonicalize_meta_github_repo(original, _renamed_map()) is original


def test_unmapped_repo_is_untouched() -> None:
    original = _meta("acme/demo")
    assert canonicalize_meta_github_repo(original, _renamed_map()) is original


def test_missing_mirror_map_is_tolerated() -> None:
    original = _meta("openJiuwen-ai/test-sync")
    assert canonicalize_meta_github_repo(original, None) is original


def test_parsed_body_flows_through_canonicalization() -> None:
    body = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 116\n"
        "github_repo: openJiuwen-ai/test-sync\n"
        "head_sha: 19b5d1dfa5bc2a7c0b954c95fb952fd8e46e99a8\n"
        "base_branch: main\n"
        "<!-- /bot1-mirror-meta -->\n"
    )
    parsed = parse_mirror_body(body)
    assert parsed is not None
    assert parsed.github_repo == "openJiuwen-ai/test-sync"
    assert (
        canonicalize_meta_github_repo(parsed, _renamed_map()).github_repo
        == "openJiuwen-ai/test-sync2"
    )
