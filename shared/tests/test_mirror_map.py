from pathlib import Path

import pytest

from shared.config.mirror_map import (
    MirrorMap,
    MirrorTarget,
    load_mirror_map,
    parse_mirror_map_raw,
    parse_mirror_target,
)


def test_parse_mirror_map_raw() -> None:
    raw = (
        "openJiuwen-ai/test-sync:openJiuwen/test-sync "
        "openJiuwen-ai/agent-core:openJiuwen/agent-core"
    )
    mapping, forks = parse_mirror_map_raw(raw)
    assert mapping["openJiuwen-ai/test-sync"] == MirrorTarget("openJiuwen", "test-sync")
    assert mapping["openJiuwen-ai/agent-core"] == MirrorTarget("openJiuwen", "agent-core")
    assert forks == {}


def test_parse_mirror_map_raw_with_external_branch_repo() -> None:
    raw = "openJiuwen-ai/test-sync:openJiuwen/test-sync@openJiuwen/bot1-ci-branches"
    mapping, forks = parse_mirror_map_raw(raw)
    target = mapping["openJiuwen-ai/test-sync"]
    assert target.full_name == "openJiuwen/test-sync"
    assert target.branch_full_name == "openJiuwen/bot1-ci-branches"
    assert target.uses_external_branch_repo is True
    assert forks == {}


def test_parse_mirror_map_raw_with_github_fork_repo() -> None:
    raw = "openJiuwen-ai/test-sync@openJiuwen-bot/bot0-branches:openJiuwen/test-sync"
    mapping, forks = parse_mirror_map_raw(raw)
    assert mapping["openJiuwen-ai/test-sync"].full_name == "openJiuwen/test-sync"
    assert forks["openJiuwen-ai/test-sync"] == "openJiuwen-bot/bot0-branches"


def test_load_mirror_map_applies_global_branch_repo(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync",
    )
    monkeypatch.setenv("BOT1_MIRROR_BRANCH_REPO", "openJiuwen/bot1-ci-branches")
    target = load_mirror_map().resolve("openJiuwen-ai/test-sync")
    assert target.full_name == "openJiuwen/test-sync"
    assert target.branch_full_name == "openJiuwen/bot1-ci-branches"


def test_load_mirror_map_applies_global_github_fork_repo(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync",
    )
    monkeypatch.setenv("BOT0_NATIVE_PR_FORK_REPO", "openJiuwen-bot/bot0-branches")
    mirror_map = load_mirror_map()
    assert mirror_map.resolve_github_fork("openJiuwen-ai/test-sync") == "openJiuwen-bot/bot0-branches"


def test_mirror_map_resolve_and_unique_targets() -> None:
    mirror_map = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync"),
            "openJiuwen-ai/agent-core": MirrorTarget("openJiuwen", "agent-core"),
        }
    )
    assert mirror_map.resolve("openJiuwen-ai/test-sync").full_name == "openJiuwen/test-sync"
    assert mirror_map.resolve("unknown/repo") is None
    assert {t.full_name for t in mirror_map.unique_gitcode_targets()} == {
        "openJiuwen/test-sync",
        "openJiuwen/agent-core",
    }


def test_resolve_gitcode_target_keeps_external_branch_repo() -> None:
    mirror_map = MirrorMap(
        entries={
            "openJiuwen-ai/test-sync": MirrorTarget(
                "openJiuwen",
                "test-sync",
                branch_owner="openjiuwen-sync",
                branch_repo="bot1-branches-test-sync",
            ),
        }
    )
    target = mirror_map.resolve_gitcode_target("openJiuwen", "test-sync")
    assert target is not None
    assert target.full_name == "openJiuwen/test-sync"
    assert target.branch_full_name == "openjiuwen-sync/bot1-branches-test-sync"
    assert target.uses_external_branch_repo is True
    # Case-insensitive match (webhook path casing can differ).
    assert (
        mirror_map.resolve_gitcode_target("openjiuwen", "Test-Sync").branch_full_name
        == "openjiuwen-sync/bot1-branches-test-sync"
    )


def test_load_mirror_map_from_env(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync openJiuwen-ai/agent-core:openJiuwen/agent-core",
    )
    mirror_map = load_mirror_map()
    assert mirror_map.default is None
    assert mirror_map.resolve("openJiuwen-ai/agent-core") == MirrorTarget("openJiuwen", "agent-core")


def test_load_mirror_map_legacy_single_target(monkeypatch) -> None:
    monkeypatch.delenv("BOT_MIRROR_MAP", raising=False)
    monkeypatch.setenv("GITCODE_OWNER", "openJiuwen")
    monkeypatch.setenv("GITCODE_REPO", "test-sync")
    mirror_map = load_mirror_map()
    assert mirror_map.entries == {}
    assert mirror_map.resolve("any/repo") == MirrorTarget("openJiuwen", "test-sync")


def test_load_mirror_map_ignores_prow_config_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prow = tmp_path / "config.yaml"
    prow.write_text(
        "ci_mirror:\n  other-gh/other: other-gc/other\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROW_CONFIG", str(prow))
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/test-sync:openJiuwen/test-sync",
    )
    mirror_map = load_mirror_map()
    assert list(mirror_map.entries.keys()) == ["openJiuwen-ai/test-sync"]
    assert "other-gh/other" not in mirror_map.entries


def test_parse_mirror_target_invalid() -> None:
    with pytest.raises(ValueError):
        parse_mirror_target("bad-entry-without-slash")
