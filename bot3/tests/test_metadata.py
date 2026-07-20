from bot3_issue_sync.metadata import (
    format_github_issue_body,
    format_github_comment_body,
    format_gitcode_issue_body,
    format_gitcode_comment_body,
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


def test_github_issue_body_default_source_is_gitcode() -> None:
    body = format_github_issue_body(
        body="Hello",
        gitcode_repo="gc/r",
        gitcode_issue_id="99",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.com/gc/r/issues/7",
        github_repo="gh/r",
        github_issue_number=12,
    )
    meta = parse_issue_meta(body)
    assert meta is not None
    assert meta["source"] == "gitcode"
    assert has_bot3_gitcode_source(body)


def test_github_issue_body_accepts_explicit_source() -> None:
    body = format_github_issue_body(
        body="Hello",
        gitcode_repo="gc/r",
        gitcode_issue_id="99",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.com/gc/r/issues/7",
        github_repo="gh/r",
        github_issue_number=12,
        source="github",
    )
    meta = parse_issue_meta(body)
    assert meta is not None
    assert meta["source"] == "github"
    assert "source: gitcode" not in body


def test_gitcode_issue_body_round_trip() -> None:
    body = format_gitcode_issue_body(
        body="From GitHub",
        github_repo="gh/r",
        github_issue_number=12,
        gitcode_repo="gc/r",
        gitcode_issue_id="99",
        gitcode_issue_number=7,
        gitcode_issue_url="https://gitcode.com/gc/r/issues/7",
        github_author="carol",
    )
    assert body.startswith("From GitHub")
    assert "source: github" in body
    assert "github_repo: gh/r" in body
    assert "github_issue_number: 12" in body
    assert "gitcode_issue_url: https://gitcode.com/gc/r/issues/7" in body
    assert "github_author: @carol" in body
    meta = parse_issue_meta(body)
    assert meta is not None
    assert meta["source"] == "github"
    assert meta["github_repo"] == "gh/r"
    assert meta["github_issue_number"] == "12"
    assert meta["gitcode_issue_number"] == "7"
    assert meta["github_author"] == "@carol"


def test_github_comment_body_default_source_is_gitcode() -> None:
    body = format_github_comment_body(
        body="c",
        gitcode_repo="gc/r",
        gitcode_issue_number=7,
        gitcode_comment_id="c1",
        gitcode_comment_url="https://gitcode.com/gc/r/issues/7#note_c1",
    )
    meta = parse_comment_meta(body)
    assert meta is not None
    assert meta["source"] == "gitcode"


def test_gitcode_comment_body_round_trip() -> None:
    body = format_gitcode_comment_body(
        body="From GitHub comment",
        github_repo="gh/r",
        github_issue_number=12,
        github_comment_id="9001",
        gitcode_repo="gc/r",
        gitcode_issue_number=7,
        gitcode_comment_id="c1",
        gitcode_comment_url="https://gitcode.com/gc/r/issues/7#note_c1",
        github_author="dave",
    )
    assert body.startswith("From GitHub comment")
    assert "source: github" in body
    assert "github_repo: gh/r" in body
    assert "github_issue_number: 12" in body
    assert "gitcode_issue_number: 7" in body
    assert "github_comment_id: 9001" in body
    assert "gitcode_comment_id: c1" in body
    assert "github_author: @dave" in body
    meta = parse_comment_meta(body)
    assert meta is not None
    assert meta["source"] == "github"
    assert meta["github_repo"] == "gh/r"
    assert meta["github_issue_number"] == "12"
    assert meta["gitcode_issue_number"] == "7"
    assert meta["github_comment_id"] == "9001"
    assert meta["gitcode_comment_id"] == "c1"
    assert meta["github_author"] == "@dave"

