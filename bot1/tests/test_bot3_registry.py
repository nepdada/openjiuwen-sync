"""Read-only Bot3 issue mapping lookups for Bot1."""

from __future__ import annotations

import json
from pathlib import Path

from bot1_pr_mirror.bot3_registry import (
    lookup_gitcode_issue_by_github,
    lookup_github_issue_by_gitcode,
)


def _sample_state(*, with_github_index: bool = True) -> dict:
    state = {
        "issues": {
            "openJiuwen/agent-core#456": {
                "gitcode_repo": "openJiuwen/agent-core",
                "gitcode_issue_number": 456,
                "github_repo": "openJiuwen-ai/agent-core",
                "github_issue_number": 715,
            }
        }
    }
    if with_github_index:
        state["github_issue_index"] = {
            "openJiuwen-ai/agent-core#715": "openJiuwen/agent-core#456"
        }
    return state


def test_lookup_gitcode_issue_by_github(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(json.dumps(_sample_state()), encoding="utf-8")

    mapping = lookup_gitcode_issue_by_github(
        path,
        github_repo="openJiuwen-ai/agent-core",
        github_issue_number=715,
    )

    assert mapping is not None
    assert mapping.gitcode_repo == "openJiuwen/agent-core"
    assert mapping.gitcode_issue_number == 456
    assert mapping.github_repo == "openJiuwen-ai/agent-core"
    assert mapping.github_issue_number == 715


def test_lookup_rebuilds_index_from_issues_when_index_missing(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(_sample_state(with_github_index=False)),
        encoding="utf-8",
    )

    mapping = lookup_gitcode_issue_by_github(
        path,
        github_repo="openJiuwen-ai/agent-core",
        github_issue_number=715,
    )

    assert mapping is not None
    assert mapping.gitcode_issue_number == 456


def test_lookup_returns_none_for_missing_file_or_mapping(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert lookup_gitcode_issue_by_github(missing, github_repo="a/b", github_issue_number=1) is None
    assert lookup_github_issue_by_gitcode(missing, gitcode_repo="a/b", gitcode_issue_number=1) is None

    path = tmp_path / "bot3-issue-state.json"
    path.write_text(json.dumps({"issues": {}}), encoding="utf-8")
    assert (
        lookup_gitcode_issue_by_github(
            path, github_repo="openJiuwen-ai/agent-core", github_issue_number=715
        )
        is None
    )
    assert (
        lookup_github_issue_by_gitcode(
            path, gitcode_repo="openJiuwen/agent-core", gitcode_issue_number=456
        )
        is None
    )


def test_lookup_github_issue_by_gitcode(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(json.dumps(_sample_state()), encoding="utf-8")

    mapping = lookup_github_issue_by_gitcode(
        path,
        gitcode_repo="openJiuwen/agent-core",
        gitcode_issue_number=456,
    )

    assert mapping is not None
    assert mapping.github_repo == "openJiuwen-ai/agent-core"
    assert mapping.github_issue_number == 715
    assert mapping.gitcode_repo == "openJiuwen/agent-core"
    assert mapping.gitcode_issue_number == 456


def test_lookup_github_issue_by_gitcode_scans_when_primary_key_mismatches(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "legacy-key": {
                        "gitcode_repo": "openJiuwen/agent-core",
                        "gitcode_issue_number": 456,
                        "github_repo": "openJiuwen-ai/agent-core",
                        "github_issue_number": 715,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    mapping = lookup_github_issue_by_gitcode(
        path,
        gitcode_repo="openJiuwen/agent-core",
        gitcode_issue_number=456,
    )

    assert mapping is not None
    assert mapping.github_issue_number == 715


def test_lookup_github_issue_by_gitcode_requires_github_side(tmp_path: Path) -> None:
    path = tmp_path / "bot3-issue-state.json"
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "openJiuwen/agent-core#456": {
                        "gitcode_repo": "openJiuwen/agent-core",
                        "gitcode_issue_number": 456,
                        "github_repo": "",
                        "github_issue_number": 0,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert (
        lookup_github_issue_by_gitcode(
            path, gitcode_repo="openJiuwen/agent-core", gitcode_issue_number=456
        )
        is None
    )
