"""Tests for visible cross-platform PR pairing lines."""

from shared.pr_pair_line import (
    canonicalize_gitcode_mr_url,
    format_pr_pair_line,
    strip_pr_pair_line,
    upsert_pr_pair_line,
)


def test_format_pr_pair_line_with_markdown_urls() -> None:
    assert (
        format_pr_pair_line(
            github_pr=42,
            gitcode_mr=18,
            github_repo="org/gh",
            gitcode_owner="openJiuwen",
            gitcode_repo="test-sync",
        )
        == (
            "Paired: [GitHub #42](https://github.com/org/gh/pull/42) "
            "↔ [GitCode !18](https://gitcode.com/openJiuwen/test-sync/merge_requests/18)"
        )
    )


def test_format_canonicalizes_explicit_gitcode_pull_url() -> None:
    assert (
        format_pr_pair_line(
            github_pr=1,
            gitcode_mr=2,
            github_url="https://github.com/a/b/pull/1",
            gitcode_url="https://gitcode.com/c/d/pull/2",
        )
        == (
            "Paired: [GitHub #1](https://github.com/a/b/pull/1) "
            "↔ [GitCode !2](https://gitcode.com/c/d/merge_requests/2)"
        )
    )


def test_canonicalize_gitcode_mr_url_pull_and_merge_requests() -> None:
    assert (
        canonicalize_gitcode_mr_url(
            "https://gitcode.com/openJiuwen/jiuwenswarm/pull/4232"
        )
        == "https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232"
    )
    assert (
        canonicalize_gitcode_mr_url(
            "https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232"
        )
        == "https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232"
    )
    assert (
        canonicalize_gitcode_mr_url(
            "",
            owner="openJiuwen",
            repo="jiuwenswarm",
            number=4232,
        )
        == "https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232"
    )


def test_upsert_idempotent_across_pull_and_merge_requests_forms() -> None:
    """Bot1 /pull/ vs Bot4 web_url /merge_requests/ must not thrash."""
    with_pull = (
        "Paired: [GitHub #1693](https://github.com/openJiuwen-ai/jiuwenswarm/pull/1693) "
        "↔ [GitCode !4232](https://gitcode.com/openJiuwen/jiuwenswarm/pull/4232)\n\n"
        "body"
    )
    with_mr = upsert_pr_pair_line(
        with_pull,
        github_pr=1693,
        gitcode_mr=4232,
        github_repo="openJiuwen-ai/jiuwenswarm",
        gitcode_owner="openJiuwen",
        gitcode_repo="jiuwenswarm",
        gitcode_url="https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232",
    )
    assert (
        "[GitCode !4232](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/4232)"
        in with_mr
    )
    assert "/pull/4232" not in with_mr

    again = upsert_pr_pair_line(
        with_mr,
        github_pr=1693,
        gitcode_mr=4232,
        github_repo="openJiuwen-ai/jiuwenswarm",
        gitcode_owner="openJiuwen",
        gitcode_repo="jiuwenswarm",
    )
    assert again == with_mr


def test_upsert_prepends_and_replaces() -> None:
    body = upsert_pr_pair_line(
        "hello",
        github_pr=1,
        gitcode_mr=2,
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    )
    assert body.startswith(
        "Paired: [GitHub #1](https://github.com/o/r/pull/1) "
        "↔ [GitCode !2](https://gitcode.com/gc/mirror/merge_requests/2)"
    )
    assert "hello" in body

    updated = upsert_pr_pair_line(
        body,
        github_pr=9,
        gitcode_mr=8,
        github_repo="o/r",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    )
    assert "GitHub #9" in updated
    assert "GitCode !8" in updated
    assert "GitHub #1" not in updated
    assert updated.count("Paired:") == 1


def test_upsert_after_bot1_meta() -> None:
    current = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 3\n"
        "<!-- /bot1-mirror-meta -->\n\n"
        "GitHub PR mirror for CodeArts CI.\n"
    )
    out = upsert_pr_pair_line(
        current,
        github_pr=3,
        gitcode_mr=11,
        github_repo="acme/demo",
        gitcode_owner="org",
        gitcode_repo="mirror",
    )
    assert out.index("<!-- /bot1-mirror-meta -->") < out.index("Paired:")
    assert out.index("Paired:") < out.index("GitHub PR mirror")
    assert "https://github.com/acme/demo/pull/3" in out
    assert "https://gitcode.com/org/mirror/merge_requests/11" in out


def test_strip_pr_pair_line_plain_and_markdown() -> None:
    plain = "Paired: GitHub #3 ↔ GitCode !11\n\nVisible"
    assert strip_pr_pair_line(plain) == "Visible"

    md = (
        "Paired: [GitHub #3](https://github.com/a/b/pull/3) "
        "↔ [GitCode !11](https://gitcode.com/c/d/merge_requests/11)\n\nVisible"
    )
    assert strip_pr_pair_line(md) == "Visible"


def test_strip_pr_pair_line_preserves_trailing_whitespace() -> None:
    body = (
        "<!-- bot1-related-issues -->\n"
        "Linked Closing Issues:\n"
        "- [#2755](https://gitcode.com/openJiuwen/jiuwenswarm/issues/2755)\n"
        "<!-- /bot1-related-issues --> "
    )
    assert strip_pr_pair_line(body) == body
    assert strip_pr_pair_line(body).endswith(" ")


def test_upsert_preserves_trailing_whitespace_when_pair_unchanged() -> None:
    body = (
        "Paired: [GitHub #1](https://github.com/a/b/pull/1) "
        "↔ [GitCode !2](https://gitcode.com/o/r/merge_requests/2)\n\n"
        "<!-- bot1-related-issues -->\n"
        "Linked Closing Issues:\n"
        "- [#9](https://gitcode.com/o/r/issues/9)\n"
        "<!-- /bot1-related-issues --> "
    )
    out = upsert_pr_pair_line(
        body,
        github_pr=1,
        gitcode_mr=2,
        github_repo="a/b",
        gitcode_owner="o",
        gitcode_repo="r",
    )
    assert out.endswith(" ")
    assert out == body


def test_strip_legacy_source_attribution_lines() -> None:
    body = (
        "GitCode PR: #9 — Hello — https://gitcode.com/o/r/merge_requests/9\n\n"
        "GitHub PR: Some title — https://github.com/a/b/pull/5\n\n"
        "Visible text"
    )
    assert strip_pr_pair_line(body) == "Visible text"


def test_upsert_strips_legacy_source_lines() -> None:
    body = (
        "GitCode PR: #9 — Hello — https://gitcode.com/o/r/pull/9\n\n"
        "body text"
    )
    out = upsert_pr_pair_line(
        body,
        github_pr=77,
        gitcode_mr=9,
        github_repo="gh/repo",
        gitcode_owner="o",
        gitcode_repo="r",
    )
    assert "GitCode PR:" not in out
    assert out.startswith("Paired:")
    assert "body text" in out
    assert "merge_requests/9" in out


def test_upsert_noop_for_invalid_numbers() -> None:
    assert upsert_pr_pair_line("x", github_pr=0, gitcode_mr=1) == "x"
    assert upsert_pr_pair_line("x", github_pr=1, gitcode_mr=0) == "x"
