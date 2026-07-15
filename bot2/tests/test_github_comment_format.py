from bot2_ci_writeback.writeback.github_comment_format import (
    REVERSE_META_START,
    format_github_to_gitcode_comment,
    truncate_summary,
)


def test_truncate_summary() -> None:
    assert truncate_summary("hello world") == "hello world"
    assert truncate_summary("x" * 100, max_len=10) == "x" * 9 + "…"


def test_format_top_level_comment() -> None:
    body = format_github_to_gitcode_comment(author="alice", body="LGTM\n")
    assert "[@alice on GitHub]:" in body
    assert "LGTM" in body
    assert body.index("[@alice on GitHub]:") < body.index(REVERSE_META_START)
    assert "回复 @" not in body


def test_format_reply_fallback_and_location() -> None:
    body = format_github_to_gitcode_comment(
        author="bob",
        body="fixed",
        reply_to_author="alice",
        reply_to_summary="please fix the flake",
        path="src/a.py",
        line=12,
    )
    assert "_Location: `src/a.py:12`_" in body
    assert "> 回复 @alice / 原评论摘要：please fix the flake" in body
