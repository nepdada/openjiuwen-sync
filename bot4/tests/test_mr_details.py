"""parse_mr_details edge cases."""

from __future__ import annotations

from types import SimpleNamespace

from bot4_pr_sync.mr_details import parse_mr_details, resolve_fetch_spec


def test_parse_dict_payload() -> None:
    mr = parse_mr_details(
        {
            "iid": 12,
            "title": "T",
            "body": "desc",
            "source_branch": "owner:feature",
            "target_branch": "main",
            "head": {"sha": "abc123def4567890abcdef1234567890abcdef12", "ref": "feature"},
            "state": "OPENED",
            "labels": ["a", {"name": "b"}, {"title": "c"}, 99],
            "html_url": "https://example/mr/12",
        },
        fallback_mr_id=1,
    )
    assert mr.merge_request_id == 12
    assert mr.source_branch == "feature"
    assert mr.head_sha == "abc123def4567890abcdef1234567890abcdef12"
    assert mr.labels == ("a", "b", "c")
    assert mr.web_url == "https://example/mr/12"
    assert resolve_fetch_spec(mr) == mr.head_sha


def test_parse_object_and_fallbacks() -> None:
    pull = SimpleNamespace(
        number=3,
        title="",
        description=None,
        source_branch=None,
        target_branch=None,
        head=SimpleNamespace(sha=None, ref="src"),
        state=None,
        labels=SimpleNamespace(name="ignored"),
        web_url=None,
        head_sha={"id": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"},
    )
    mr = parse_mr_details(
        pull,
        fallback_mr_id=99,
        fallback_title="",
        fallback_description="fb-desc",
        fallback_source_branch="",
        fallback_target_branch="develop",
        fallback_head_sha="",
        fallback_labels=["fb"],
    )
    assert mr.merge_request_id == 3
    assert mr.title == "GitCode MR #3"
    assert mr.description == "fb-desc"
    assert mr.source_branch == "src"
    assert mr.target_branch == "develop"
    assert mr.head_sha == "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    assert mr.labels == ("fb",)


def test_resolve_fetch_spec_fallbacks() -> None:
    from bot4_pr_sync.mr_details import GitCodeMrDetails

    empty = GitCodeMrDetails(
        merge_request_id=1,
        title="t",
        description="",
        source_branch="",
        target_branch="main",
        head_sha="",
        state="opened",
        labels=(),
    )
    assert resolve_fetch_spec(empty) == ""
    with_branch = GitCodeMrDetails(
        merge_request_id=1,
        title="t",
        description="",
        source_branch="feat",
        target_branch="main",
        head_sha="",
        state="opened",
        labels=(),
    )
    assert resolve_fetch_spec(with_branch) == "feat"
