"""Read-only Bot4 PR mapping lookups for Bot1."""

from __future__ import annotations

import json
from pathlib import Path

from bot1_pr_mirror.bot4_registry import lookup_gitcode_pr_by_github
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def _renamed_map() -> MirrorMap:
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


def test_lookup_gitcode_pr_by_github(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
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
    mapped = lookup_gitcode_pr_by_github(path, github_repo="gh/old", github_pr=9)
    assert mapped is not None
    assert mapped.gitcode_mr == 70
    assert mapped.gitcode_repo == "gc/old"


def test_lookup_gitcode_pr_by_github_former_name(tmp_path: Path) -> None:
    path = tmp_path / "bot4-pr-state.json"
    path.write_text(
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
    assert (
        lookup_gitcode_pr_by_github(path, github_repo="gh/new", github_pr=9) is None
    )
    mapped = lookup_gitcode_pr_by_github(
        path,
        github_repo="gh/new",
        github_pr=9,
        mirror_map=_renamed_map(),
    )
    assert mapped is not None
    assert mapped.gitcode_mr == 70
    assert mapped.github_repo == "gh/old"
