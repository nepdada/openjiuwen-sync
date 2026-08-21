"""Unit tests for release sync helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot5_release_sync.sync_releases import (
    GcTagInfo,
    SyncRepoResult,
    _retry_transient,
    github_asset_upload_name,
    is_gc_auto_source_package,
    normalize_sha,
    rewrite_release_body,
    should_skip_old_tag,
    sort_semantic_version,
    tag_sha_mismatch,
)


def test_rewrite_release_body_rewrites_repo_links() -> None:
    body = "See https://gitcode.com/gc-org/repo/tree/main/README.md"
    out = rewrite_release_body(
        body, gc_user="gc-org", gc_repo="repo", gh_user="gh-org", gh_repo="repo"
    )
    assert out == "See https://github.com/gh-org/repo/tree/main/README.md"


def test_rewrite_release_body_keeps_issue_links() -> None:
    body = "Fixes https://gitcode.com/gc-org/repo/issues/12"
    out = rewrite_release_body(
        body, gc_user="gc-org", gc_repo="repo", gh_user="gh-org", gh_repo="repo"
    )
    assert "gitcode.com/gc-org/repo/issues/12" in out


def test_tag_sha_mismatch_when_different() -> None:
    msg = tag_sha_mismatch(gc_sha="aaa", gh_sha="bbb", require_match=True)
    assert msg is not None
    assert "aaa" in msg and "bbb" in msg


def test_tag_sha_mismatch_ok_when_missing_on_github() -> None:
    assert tag_sha_mismatch(gc_sha="aaa", gh_sha=None, require_match=True) is None


def test_is_gc_auto_source_package_zip() -> None:
    asset = {"name": "v1.0.0.zip", "browser_download_url": "https://gitcode.com/x/-/archive/v1.0.0.zip"}
    assert is_gc_auto_source_package(asset, tag="v1.0.0", repo="repo") is True


def test_is_gc_auto_source_package_keeps_wheel() -> None:
    asset = {"name": "pkg-1.0.0-py3-none-any.whl", "browser_download_url": ""}
    assert is_gc_auto_source_package(asset, tag="v1.0.0", repo="repo") is False


def test_github_asset_upload_name_renames_tag_only_archive() -> None:
    assert github_asset_upload_name("v1.0.0.zip", tag="v1.0.0", repo="myrepo") == "myrepo-v1.0.0.zip"


def test_github_asset_upload_name_leaves_wheel() -> None:
    name = "openjiuwen-0.1.12-py3-none-any.whl"
    assert github_asset_upload_name(name, tag="v0.1.12", repo="agent-core") == name


def test_should_skip_old_tag() -> None:
    old = GcTagInfo(
        sha="abc",
        created_at=datetime.now(timezone.utc) - timedelta(days=20),
    )
    assert should_skip_old_tag(old, max_age_days=10) is True
    assert should_skip_old_tag(old, max_age_days=0) is False
    assert should_skip_old_tag(GcTagInfo(sha="abc"), max_age_days=10) is False


def test_retry_transient_retries_gitcode_http_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise GitCodeHTTPStatusError(
                "service unavailable", status_code=503, payload=None
            )
        return "ok"

    assert _retry_transient(flaky, retries=3, label="download asset") == "ok"
    assert calls["n"] == 3


@pytest.mark.parametrize(
    "status,payload",
    [
        (429, None),
        (500, {"error_code": 429, "error_message": "invokes this api is too large"}),
    ],
)
def test_retry_transient_does_not_retry_gitcode_quota(
    monkeypatch: pytest.MonkeyPatch, status: int, payload: object
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def quota_limited() -> str:
        calls["n"] += 1
        raise GitCodeHTTPStatusError("quota", status_code=status, payload=payload)

    with pytest.raises(GitCodeHTTPStatusError):
        _retry_transient(quota_limited, retries=3, label="download asset")
    assert calls["n"] == 1


def test_retry_transient_does_not_retry_wrapped_quota_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}
    request = httpx.Request("POST", "https://api.gitcode.com/api/v5/repos/o/r/releases")
    response = httpx.Response(
        500, json={"error_code": 429, "error_message": "too large"}, request=request
    )

    def quota_limited() -> str:
        calls["n"] += 1
        raise httpx.HTTPStatusError("quota", request=request, response=response)

    with pytest.raises(httpx.HTTPStatusError):
        _retry_transient(quota_limited, retries=3, label="upload asset")
    assert calls["n"] == 1


def test_retry_transient_still_retries_github_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}
    request = httpx.Request("POST", "https://api.github.com/repos/o/r/releases")
    response = httpx.Response(
        429, json={"message": "too many requests"}, request=request
    )

    def throttled() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise httpx.HTTPStatusError("throttled", request=request, response=response)
        return "ok"

    assert _retry_transient(throttled, retries=3, label="upload asset") == "ok"
    assert calls["n"] == 2


def test_retry_transient_still_retries_github_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}
    request = httpx.Request("POST", "https://api.github.com/repos/o/r/releases")
    response = httpx.Response(500, json={"message": "server error"}, request=request)

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise httpx.HTTPStatusError("boom", request=request, response=response)
        return "ok"

    assert _retry_transient(flaky, retries=3, label="upload asset") == "ok"
    assert calls["n"] == 2


def test_retry_transient_does_not_retry_gitcode_4xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bot5_release_sync.sync_releases.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def permanent() -> str:
        calls["n"] += 1
        raise GitCodeHTTPStatusError("forbidden", status_code=403, payload=None)

    with pytest.raises(GitCodeHTTPStatusError):
        _retry_transient(permanent, retries=3, label="download asset")
    assert calls["n"] == 1


def test_normalize_and_sort_helpers() -> None:
    assert normalize_sha(" ABC ") == "abc"
    assert sort_semantic_version("v1.2.3")[0] == 0
    assert sort_semantic_version("v1.2.3")[1:4] == (1, 2, 3)
    assert sort_semantic_version("not-a-version")[0] == 1
    assert sorted(["v2.0.0", "v1.10.0", "beta"], key=sort_semantic_version) == [
        "v1.10.0",
        "v2.0.0",
        "beta",
    ]


def test_tag_sha_mismatch_edges() -> None:
    assert tag_sha_mismatch(gc_sha="a", gh_sha="a", require_match=False) is None
    assert tag_sha_mismatch(gc_sha="", gh_sha="a", require_match=True) is not None
    assert tag_sha_mismatch(gc_sha="aaa", gh_sha="AAA", require_match=True) is None


def test_sync_repo_result_has_problems() -> None:
    assert SyncRepoResult().has_problems is False
    assert SyncRepoResult(upload_failures=1).has_problems is True
    assert SyncRepoResult(sha_blocks=["x"]).has_problems is True
    assert SyncRepoResult(commit_blocks=["x"]).has_problems is True
    assert SyncRepoResult(sync_errors=["x"]).has_problems is True
