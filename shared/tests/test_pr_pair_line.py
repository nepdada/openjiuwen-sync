"""Tests for visible cross-platform PR pairing lines."""

from shared.pr_pair_line import (
    format_pr_pair_line,
    strip_pr_pair_line,
    upsert_pr_pair_line,
)


def test_format_pr_pair_line() -> None:
    assert (
        format_pr_pair_line(github_pr=42, gitcode_mr=18)
        == "Paired: GitHub #42 ↔ GitCode !18"
    )


def test_upsert_prepends_and_replaces() -> None:
    body = upsert_pr_pair_line("hello", github_pr=1, gitcode_mr=2)
    assert body.startswith("Paired: GitHub #1 ↔ GitCode !2")
    assert "hello" in body

    updated = upsert_pr_pair_line(body, github_pr=9, gitcode_mr=8)
    assert "Paired: GitHub #9 ↔ GitCode !8" in updated
    assert "Paired: GitHub #1 ↔ GitCode !2" not in updated
    assert updated.count("Paired:") == 1


def test_upsert_after_bot1_meta() -> None:
    current = (
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 3\n"
        "<!-- /bot1-mirror-meta -->\n\n"
        "GitHub PR mirror for CodeArts CI.\n"
    )
    out = upsert_pr_pair_line(current, github_pr=3, gitcode_mr=11)
    assert out.index("<!-- /bot1-mirror-meta -->") < out.index("Paired:")
    assert out.index("Paired:") < out.index("GitHub PR mirror")


def test_strip_pr_pair_line() -> None:
    body = "Paired: GitHub #3 ↔ GitCode !11\n\nVisible"
    assert strip_pr_pair_line(body) == "Visible"


def test_upsert_noop_for_invalid_numbers() -> None:
    assert upsert_pr_pair_line("x", github_pr=0, gitcode_mr=1) == "x"
    assert upsert_pr_pair_line("x", github_pr=1, gitcode_mr=0) == "x"
