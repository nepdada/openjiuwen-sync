"""Tests for Bot0 export naming."""

from __future__ import annotations

from bot0_gitcode_sync.naming import export_pr_title


def test_export_pr_title_without_original_title() -> None:
    assert export_pr_title(
        gitcode_repo="openJiuwen/jiuwenswarm",
        gitcode_mr_id=15,
    ) == "[mirror] openJiuwen/jiuwenswarm#15"


def test_export_pr_title_with_original_title() -> None:
    title = export_pr_title(
        gitcode_repo="openJiuwen/jiuwenswarm",
        gitcode_mr_id=15,
        gitcode_mr_title="feat(browser,context): add tracing hooks",
    )
    assert title == "[mirror] openJiuwen/jiuwenswarm#15: feat(browser,context): add tracing hooks"


def test_export_pr_title_truncates_long_original_title() -> None:
    long_title = "x" * 100
    title = export_pr_title(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr_id=1,
        gitcode_mr_title=long_title,
    )
    assert title.startswith("[mirror] openJiuwen/test-sync#1: ")
    assert title.endswith("...")
    assert len(title.split(": ", 1)[1]) == 80
