from shared.config.mirror_map import MirrorMap, MirrorTarget

from bot3_issue_sync.mirror import resolve_gitcode_repo, resolve_github_repo


def test_unique_reverse_ok() -> None:
    mm = MirrorMap(entries={"gh/a": MirrorTarget("gc", "r")})
    r = resolve_github_repo(mm, "gc/r")
    assert r.status == "ok" and r.github_repo == "gh/a"


def test_forward_lookup_returns_gitcode_target() -> None:
    mm = MirrorMap(entries={"gh/a": MirrorTarget("gc", "r")})

    target = resolve_gitcode_repo(mm, "gh/a")

    assert target is not None
    assert target.full_name == "gc/r"


def test_ambiguous_reverse() -> None:
    mm = MirrorMap(
        entries={
            "gh/a": MirrorTarget("gc", "r"),
            "gh/b": MirrorTarget("gc", "r"),
        }
    )
    r = resolve_github_repo(mm, "gc/r")
    assert r.status == "ambiguous"
    assert set(r.candidates) == {"gh/a", "gh/b"}


def test_unmapped_reverse() -> None:
    mm = MirrorMap(entries={"gh/a": MirrorTarget("gc", "other")})
    r = resolve_github_repo(mm, "gc/r")
    assert r.status == "unmapped"
    assert r.github_repo == ""
    assert r.candidates == ()


def test_default_only_match_is_unmapped() -> None:
    mm = MirrorMap(entries={}, default=MirrorTarget("gc", "r"))
    r = resolve_github_repo(mm, "gc/r")
    assert r.status == "unmapped"


def test_default_does_not_create_ambiguity_with_single_entry() -> None:
    mm = MirrorMap(
        entries={"gh/a": MirrorTarget("gc", "r")},
        default=MirrorTarget("gc", "r"),
    )
    r = resolve_github_repo(mm, "gc/r")
    assert r.status == "ok" and r.github_repo == "gh/a"

