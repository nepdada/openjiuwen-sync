from bot2_ci_writeback.writeback.github_comment_format import (
    REVERSE_META_START,
    format_github_review_submission,
)


def test_format_review_with_body_and_locations() -> None:
    body = format_github_review_submission(
        author="alice",
        state="COMMENTED",
        body="Ok",
        locations=[("a.py", 3), ("b.md", 0)],
    )
    assert "@alice submitted a GitHub review:" in body
    assert "[@alice submitted a GitHub review]:" not in body
    assert "**State:** `COMMENTED`" in body
    assert "\nOk\n" in body
    assert "- `a.py:3`" in body
    assert "- `b.md`" in body
    assert body.rstrip().endswith(REVERSE_META_START)


def test_format_empty_body_still_lists_locations() -> None:
    body = format_github_review_submission(
        author="bob",
        state="APPROVED",
        body="",
        locations=[("x.txt", 1)],
    )
    assert "**State:** `APPROVED`" in body
    assert "- `x.txt:1`" in body
    assert "\n\n\n" not in body
