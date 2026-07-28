"""Tests for Bot4 GitCode↔GitHub reverse map helpers."""

from __future__ import annotations

from bot4_pr_sync.mirror import is_mapped_gitcode_repo, resolve_github_repo
from shared.config.mirror_map import MirrorMap, MirrorTarget


def _map() -> MirrorMap:
    return MirrorMap(
        entries={
            "openJiuwen-ai/agent-core": MirrorTarget("openJiuwen", "agent-core"),
        },
        github_fork_repos={
            "openJiuwen-ai/agent-core": "openjiuwenai/bot0-branches-agent-core",
        },
    )


def test_is_mapped_gitcode_repo_true_for_configured() -> None:
    assert is_mapped_gitcode_repo(_map(), "openJiuwen/agent-core") is True
    assert is_mapped_gitcode_repo(_map(), "OpenJiuwen/Agent-Core") is True


def test_is_mapped_gitcode_repo_false_for_foreign() -> None:
    assert is_mapped_gitcode_repo(_map(), "openJiuwen/jiuwenswarm") is False
    assert is_mapped_gitcode_repo(_map(), "openJiuwen/test-sync") is False
    assert is_mapped_gitcode_repo(_map(), "") is False


def test_resolve_github_repo_foreign_is_unmapped() -> None:
    result = resolve_github_repo(_map(), "openJiuwen/jiuwenswarm")
    assert result.status == "unmapped"
