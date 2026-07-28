"""Tests for shared Bot4 PR sync metadata helpers."""

from __future__ import annotations

from shared.bot4_pr_sync import (
    BOT4_META_START,
    DEFAULT_BOT4_BRANCH_PREFIX,
    SYNC_MANAGED_LABEL,
    bot4_branch_name,
    format_bot4_meta,
    has_bot4_meta,
    parse_bot4_meta,
    strip_bot4_meta,
    upsert_bot4_meta,
)


def test_bot4_branch_name_default_prefix() -> None:
    assert bot4_branch_name(123) == "sync/pr-123"
    assert bot4_branch_name(7, prefix=DEFAULT_BOT4_BRANCH_PREFIX) == "sync/pr-7"


def test_format_and_parse_roundtrip() -> None:
    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=123,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=456,
        github_branch="sync/pr-123",
    )
    assert meta.startswith(BOT4_META_START)
    assert "gitcode_mr: 123" in meta
    assert "github_pr: 456" in meta

    body = f"Original description\n\n{meta}"
    parsed = parse_bot4_meta(body)
    assert parsed is not None
    assert parsed.gitcode_repo == "openJiuwen/test-sync"
    assert parsed.gitcode_mr == 123
    assert parsed.github_repo == "openJiuwen-ai/test-sync"
    assert parsed.github_pr == 456
    assert parsed.github_branch == "sync/pr-123"
    assert parsed.source == "gitcode"
    assert parsed.schema_version == "1"


def test_has_bot4_meta() -> None:
    assert has_bot4_meta("") is False
    assert has_bot4_meta(None) is False
    assert has_bot4_meta("hello") is False
    assert has_bot4_meta(f"x\n{BOT4_META_START}\nsource: gitcode\n-->") is True


def test_upsert_appends_and_replaces() -> None:
    fields = {
        "gitcode_repo": "openJiuwen/test-sync",
        "gitcode_mr": "11",
        "github_repo": "openJiuwen-ai/test-sync",
        "github_pr": "22",
        "github_branch": "sync/pr-11",
    }
    first = upsert_bot4_meta("Hello PR", fields=fields)
    assert first.startswith("Hello PR")
    assert "github_pr: 22" in first

    fields["github_pr"] = "33"
    second = upsert_bot4_meta(first, fields=fields)
    assert second.count(BOT4_META_START) == 1
    assert "github_pr: 33" in second
    assert "github_pr: 22" not in second
    assert "Hello PR" in second


def test_strip_bot4_meta() -> None:
    body = upsert_bot4_meta(
        "Visible text",
        fields={
            "gitcode_repo": "a/b",
            "gitcode_mr": "1",
            "github_repo": "c/d",
            "github_pr": "2",
            "github_branch": "sync/pr-1",
        },
    )
    assert strip_bot4_meta(body) == "Visible text"


def test_bot4_managed_body_equivalent_ignores_block_order() -> None:
    from shared.bot4_pr_sync import bot4_managed_body_equivalent

    meta = format_bot4_meta(
        gitcode_repo="openJiuwen/jiuwenswarm",
        gitcode_mr=4236,
        github_repo="openJiuwen-ai/jiuwenswarm",
        github_pr=1718,
        github_branch="sync/pr-4236",
    )
    related = (
        "<!-- related-issues -->\n"
        "Linked Closing Issues:\n"
        "- [#2651](https://gitcode.com/openJiuwen/jiuwenswarm/issues/2651)\n"
        "<!-- /related-issues -->"
    )
    human = "MR description"
    meta_then_related = f"{human}\n\n{meta}\n\n{related}"
    related_then_meta = f"{human}\n\n{related}\n\n{meta}"
    assert bot4_managed_body_equivalent(meta_then_related, related_then_meta) is True
    assert bot4_managed_body_equivalent(meta_then_related, meta_then_related) is True
    changed = related_then_meta.replace("#2651", "#9999")
    assert bot4_managed_body_equivalent(meta_then_related, changed) is False


def test_parse_incomplete_meta_returns_none() -> None:
    incomplete = f"{BOT4_META_START}\nschema_version: 1\ngitcode_mr: 1\n-->"
    assert parse_bot4_meta(incomplete) is None


def test_sync_managed_label_constant() -> None:
    assert SYNC_MANAGED_LABEL == "sync-managed"
