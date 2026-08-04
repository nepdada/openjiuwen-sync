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
    assert "@alice on GitHub:" in body
    assert "[@alice on GitHub]:" not in body
    assert "LGTM" in body
    assert body.index("@alice on GitHub:") < body.index("LGTM")
    assert body.index("LGTM") < body.index(REVERSE_META_START)
    assert "回复 @" not in body
    # Blank line after attribution so body text is not glued to the label.
    assert "@alice on GitHub:\n\nLGTM" in body


def test_format_does_not_look_like_markdown_reference_link() -> None:
    """``[label]: url`` would hide the next line; attribution must not use that form."""
    body = format_github_to_gitcode_comment(author="ShowHsiang", body="please run checks")
    assert not body.lstrip().startswith("[")
    assert "@ShowHsiang on GitHub:\n\nplease run checks" in body


def test_format_command_only_is_bare_without_marker() -> None:
    bare = format_github_to_gitcode_comment(author="openjiuwenai", body="ci-pipeline")
    assert bare == "ci-pipeline"
    enterprise = format_github_to_gitcode_comment(
        author="openjiuwenai", body="ci-pipeline-enterprise"
    )
    assert enterprise == "ci-pipeline-enterprise"
    assert "on GitHub:" not in bare
    assert "on GitHub:" not in enterprise
    assert REVERSE_META_START not in bare
    assert REVERSE_META_START not in enterprise

    slash = format_github_to_gitcode_comment(author="openjiuwenai", body="/lgtm")
    assert slash == "/lgtm"
    assert REVERSE_META_START not in slash

    # Trailing whitespace/newlines from GitHub must not survive.
    assert format_github_to_gitcode_comment(author="a", body="ci-pipeline\n") == "ci-pipeline"
    assert (
        format_github_to_gitcode_comment(author="a", body="ci-pipeline-enterprise\n")
        == "ci-pipeline-enterprise"
    )
    assert (
        format_github_to_gitcode_comment(author="a", body="\nci-pipeline-enterprise\n")
        == "ci-pipeline-enterprise"
    )
    assert "\n" not in format_github_to_gitcode_comment(
        author="a", body="ci-pipeline-enterprise\n"
    )
    assert format_github_to_gitcode_comment(author="a", body="/approve\n") == "/approve"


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
