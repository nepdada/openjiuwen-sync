import pytest

from shared.config.mirror_map import (
    MirrorMap,
    MirrorTarget,
    load_mirror_map,
)


def _map(**kwargs) -> MirrorMap:
    return MirrorMap(
        entries={
            "openJiuwen-ai/workswarm": MirrorTarget("openJiuwen", "workswarm"),
            "openJiuwen-ai/agent-core": MirrorTarget("openJiuwen", "agent-core"),
        },
        **kwargs,
    )


def test_empty_aliases_do_not_involve_unrelated_repos() -> None:
    mm = _map()
    assert mm.has_aliases is False
    assert mm.involved_github("openJiuwen-ai/agent-core") is False
    assert mm.involved_gitcode("openJiuwen/agent-core") is False
    assert mm.canonicalize_github("openJiuwen-ai/agent-core") == "openJiuwen-ai/agent-core"
    assert mm.lookup_names_github("openJiuwen-ai/agent-core") == (
        "openJiuwen-ai/agent-core",
    )


def test_empty_aliases_do_not_casefold_gitcode_to_map_spelling() -> None:
    mm = _map()
    assert mm.canonicalize_gitcode("OpenJiuwen/workswarm") == "OpenJiuwen/workswarm"
    assert mm.same_gitcode("OpenJiuwen/workswarm", "openJiuwen/workswarm") is True


def test_github_alias_canonicalizes_and_lists_lookup_names(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm "
        "openJiuwen-ai/agent-core:openJiuwen/agent-core",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/jiuwenswarm=openJiuwen-ai/workswarm",
    )
    mm = load_mirror_map()
    assert mm.has_aliases is True
    assert mm.involved_github("openJiuwen-ai/workswarm") is True
    assert mm.involved_github("openJiuwen-ai/jiuwenswarm") is True
    assert mm.involved_github("openJiuwen-ai/agent-core") is False
    assert mm.canonicalize_github("openJiuwen-ai/jiuwenswarm") == "openJiuwen-ai/workswarm"
    assert mm.canonicalize_github("openJiuwen-ai/workswarm") == "openJiuwen-ai/workswarm"
    assert mm.lookup_names_github("openJiuwen-ai/workswarm") == (
        "openJiuwen-ai/workswarm",
        "openJiuwen-ai/jiuwenswarm",
    )
    assert mm.lookup_names_github("openJiuwen-ai/jiuwenswarm") == (
        "openJiuwen-ai/workswarm",
        "openJiuwen-ai/jiuwenswarm",
    )
    assert mm.same_github("openJiuwen-ai/jiuwenswarm", "openJiuwen-ai/workswarm") is True
    assert mm.same_github("openJiuwen-ai/jiuwenswarm", "openJiuwen-ai/agent-core") is False
    assert mm.resolve("openJiuwen-ai/jiuwenswarm") == MirrorTarget(
        "openJiuwen", "workswarm"
    )


def test_gitcode_alias_is_case_insensitive(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen/jiuwenswarm=openJiuwen/workswarm",
    )
    mm = load_mirror_map()
    assert mm.involved_gitcode("openJiuwen/workswarm") is True
    assert mm.involved_gitcode("OpenJiuwen/Workswarm") is True
    assert mm.involved_gitcode("openJiuwen/jiuwenswarm") is True
    assert mm.canonicalize_gitcode("OpenJiuwen/JiuwenSwarm") == "openJiuwen/workswarm"
    assert mm.same_gitcode("openJiuwen/jiuwenswarm", "openJiuwen/workswarm") is True
    result = mm.reverse_github_repo("openJiuwen/jiuwenswarm")
    assert result.status == "ok"
    assert result.github_repo == "openJiuwen-ai/workswarm"
    assert mm.reverse_github_repo("openJiuwen/workswarm").status == "ok"


def test_alias_chain_flattens_to_current_canonical(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/fooswarm:openJiuwen/fooswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/jiuwenswarm=openJiuwen-ai/workswarm "
        "openJiuwen-ai/workswarm=openJiuwen-ai/fooswarm "
        "openJiuwen/jiuwenswarm=openJiuwen/workswarm "
        "openJiuwen/workswarm=openJiuwen/fooswarm",
    )
    mm = load_mirror_map()
    assert mm.canonicalize_github("openJiuwen-ai/jiuwenswarm") == "openJiuwen-ai/fooswarm"
    names = mm.lookup_names_github("openJiuwen-ai/fooswarm")
    assert names[0] == "openJiuwen-ai/fooswarm"
    assert set(names) == {
        "openJiuwen-ai/fooswarm",
        "openJiuwen-ai/workswarm",
        "openJiuwen-ai/jiuwenswarm",
    }
    gc_names = mm.lookup_names_gitcode("openJiuwen/fooswarm")
    assert gc_names[0] == "openJiuwen/fooswarm"
    assert set(gc_names) == {
        "openJiuwen/fooswarm",
        "openJiuwen/workswarm",
        "openJiuwen/jiuwenswarm",
    }


def test_github_aliases_do_not_make_reverse_lookup_ambiguous(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/jiuwenswarm=openJiuwen-ai/workswarm",
    )
    mm = load_mirror_map()
    result = mm.reverse_github_repo("openJiuwen/workswarm")
    assert result.status == "ok"
    assert result.github_repo == "openJiuwen-ai/workswarm"
    assert result.candidates == ()


def test_alias_cycle_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/a=openJiuwen-ai/b openJiuwen-ai/b=openJiuwen-ai/a",
    )
    with pytest.raises(ValueError, match="cycle"):
        load_mirror_map()


def test_alias_to_unknown_canonical_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/jiuwenswarm=openJiuwen-ai/missing",
    )
    with pytest.raises(ValueError, match="unknown"):
        load_mirror_map()


def test_duplicate_alias_to_two_canonicals_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm:openJiuwen/workswarm "
        "openJiuwen-ai/agent-core:openJiuwen/agent-core",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/old=openJiuwen-ai/workswarm "
        "openJiuwen-ai/old=openJiuwen-ai/agent-core",
    )
    with pytest.raises(ValueError, match="two canonical"):
        load_mirror_map()


def test_resolve_github_fork_uses_canonical(monkeypatch) -> None:
    monkeypatch.setenv(
        "BOT_MIRROR_MAP",
        "openJiuwen-ai/workswarm@openJiuwen-bot/fork:openJiuwen/workswarm",
    )
    monkeypatch.setenv(
        "BOT_REPO_ALIASES",
        "openJiuwen-ai/jiuwenswarm=openJiuwen-ai/workswarm",
    )
    mm = load_mirror_map()
    assert (
        mm.resolve_github_fork("openJiuwen-ai/jiuwenswarm") == "openJiuwen-bot/fork"
    )
