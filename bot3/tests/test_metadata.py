from bot3_issue_sync.metadata import (
    format_github_issue_body,
    format_github_comment_body,
    parse_issue_meta,
    parse_comment_meta,
    has_bot3_gitcode_source,
)


def test_issue_body_layout_and_parse() -> None:
    body = format_github_issue_body(
        body="Hello",
        gitcode_repo="gc/r",
        gitcode_issue_id="99",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.com/gc/r/issues/7",
        github_repo="gh/r",
        github_issue_number=0,
        gitcode_author="@alice",
    )
    assert body.startswith("Hello")
    assert "Mirrored from GitCode" not in body
    assert "@alice" not in body.split("<!--")[0]
    assert "schema_version: 1" in body
    assert "source: gitcode" in body
    assert "gitcode_issue_url: https://gitcode.com/gc/r/issues/7" in body
    assert "gitcode_author: @alice" in body
    meta = parse_issue_meta(body)
    assert meta is not None
    assert meta["gitcode_issue_number"] == "7"
    assert meta["gitcode_issue_url"] == "https://gitcode.com/gc/r/issues/7"
    assert meta["gitcode_author"] == "@alice"
    assert has_bot3_gitcode_source(body)


def test_comment_body_excludes_github_comment_id() -> None:
    body = format_github_comment_body(
        body="c",
        gitcode_repo="gc/r",
        gitcode_issue_number=7,
        gitcode_comment_id="c1",
        gitcode_comment_url="https://gitcode.com/gc/r/issues/7#note_c1",
        gitcode_author="@bob",
    )
    assert "Mirrored from GitCode" not in body
    assert "@bob" not in body.split("<!--")[0]
    assert "gitcode_comment_id: c1" in body
    assert "gitcode_comment_url: https://gitcode.com/gc/r/issues/7#note_c1" in body
    assert "gitcode_author: @bob" in body
    assert "github_comment_id" not in body
    assert parse_comment_meta(body)["gitcode_comment_id"] == "c1"
    assert parse_comment_meta(body)["gitcode_author"] == "@bob"


def test_missing_author_omits_metadata_field() -> None:
    issue = format_github_issue_body(
        body="Hello",
        gitcode_repo="gc/r",
        gitcode_issue_id="99",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.com/gc/r/issues/7",
        github_repo="gh/r",
        github_issue_number=1,
    )
    comment = format_github_comment_body(
        body="c",
        gitcode_repo="gc/r",
        gitcode_issue_number=7,
        gitcode_comment_id="c1",
        gitcode_comment_url="https://gitcode.com/gc/r/issues/7#note_c1",
    )
    assert "gitcode_author" not in issue
    assert "gitcode_author" not in comment
