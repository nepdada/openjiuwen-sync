"""Tests for GitHub native-export markers and GitCode source attribution."""

from __future__ import annotations

from shared.github_native_export import (
    format_gitcode_pr_source_line,
    prepend_gitcode_pr_source_line,
    strip_gitcode_pr_source_line,
)


def test_format_gitcode_pr_source_line_with_title_and_url() -> None:
    line = format_gitcode_pr_source_line(
        gitcode_mr=123,
        title="Add feature",
        web_url="https://gitcode.com/openJiuwen/test-sync/merge_requests/123",
    )
    assert (
        line
        == "GitCode PR: #123 — Add feature — https://gitcode.com/openJiuwen/test-sync/merge_requests/123"
    )


def test_format_gitcode_pr_source_line_number_only() -> None:
    assert format_gitcode_pr_source_line(gitcode_mr=7) == "GitCode PR: #7"


def test_prepend_replaces_existing_source_line() -> None:
    body = prepend_gitcode_pr_source_line(
        "GitCode PR: #1 — old\n\nVisible text",
        gitcode_mr=9,
        title="Hello",
        web_url="https://gitcode.com/a/b/merge_requests/9",
    )
    assert body.startswith(
        "GitCode PR: #9 — Hello — https://gitcode.com/a/b/merge_requests/9"
    )
    assert "Visible text" in body
    assert "GitCode PR: #1" not in body
    assert strip_gitcode_pr_source_line(body) == "Visible text"
