"""sync_repo_releases error paths: spool OSError is recorded, quota pauses the repo."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot5_release_sync.config import Bot5Config
from bot5_release_sync.github_client import GitHubRelease
from bot5_release_sync.sync_releases import sync_repo_releases
from shared.config import MirrorMap, MirrorTarget
from shared.github_app import GitHubAppCredentials


def _cfg(tmp_dir: Path) -> Bot5Config:
    return Bot5Config(
        github_app=GitHubAppCredentials(
            app_id="1",
            private_key_pem="-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----\n",
            installation_id="1",
        ),
        mirror_map=MirrorMap(
            entries={"gh-org/repo": MirrorTarget(gitcode_owner="gc-org", gitcode_repo="repo")}
        ),
        gitcode_token="gc-token",
        tmp_dir=tmp_dir,
        require_tag_sha_match=False,
        upload_retries=0,
    )


def test_sync_records_spool_oserror_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Make mkdir fail: tmp_dir path is an existing file, not a directory.
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("x", encoding="utf-8")

    gc_release = SimpleNamespace(
        tag_name="v1.0.0",
        name="v1.0.0",
        body="",
        target_commitish="abc123",
        prerelease=False,
        assets=[
            {
                "name": "big.bin",
                "browser_download_url": (
                    "https://gitcode.com/gc-org/repo/-/releases/v1.0.0/downloads/big.bin"
                ),
            }
        ],
    )
    gc_tag = SimpleNamespace(
        name="v1.0.0",
        commit=SimpleNamespace(sha="abc123", date=None),
        tagger=None,
    )

    gc_client = MagicMock()
    gc_client.releases.list.return_value = [gc_release]
    gc_client.tags.list.return_value = [gc_tag]
    gc_client.__enter__.return_value = gc_client
    gc_client.__exit__.return_value = None

    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.GitCode",
        lambda **_kwargs: gc_client,
    )

    gh_rel = GitHubRelease(
        id=42,
        tag_name="v1.0.0",
        name="v1.0.0",
        body="",
        upload_url="https://uploads.github.com/repos/gh-org/repo/releases/42/assets{?name,label}",
        prerelease=False,
        assets=[],
    )
    gh_client = MagicMock()
    gh_client.list_releases.return_value = [gh_rel]
    gh_client.get_tag_commit_sha.return_value = "abc123"

    result = sync_repo_releases(
        _cfg(blocked),
        gh_user="gh-org",
        gh_repo="repo",
        gc_user="gc-org",
        gc_repo="repo",
        gh_client=gh_client,
    )

    assert result.upload_failures == 1
    assert result.sync_errors
    assert any("big.bin" in msg for msg in result.sync_errors)
    # Must not crash the whole repo sync — function returns a result object.
    assert result.has_problems is True


def test_sync_stops_repo_assets_on_gitcode_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _asset(name: str) -> dict:
        return {
            "name": name,
            "browser_download_url": (
                f"https://gitcode.com/gc-org/repo/-/releases/v1.0.0/downloads/{name}"
            ),
        }

    gc_release = SimpleNamespace(
        tag_name="v1.0.0",
        name="v1.0.0",
        body="",
        target_commitish="abc123",
        prerelease=False,
        assets=[_asset("first.bin"), _asset("second.bin"), _asset("third.bin")],
    )
    gc_tag = SimpleNamespace(
        name="v1.0.0",
        commit=SimpleNamespace(sha="abc123", date=None),
        tagger=None,
    )

    gc_client = MagicMock()
    gc_client.releases.list.return_value = [gc_release]
    gc_client.tags.list.return_value = [gc_tag]
    gc_client.__enter__.return_value = gc_client
    gc_client.__exit__.return_value = None

    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.GitCode",
        lambda **_kwargs: gc_client,
    )

    downloads: list[str] = []

    def quota_download(_client, _dest, *, tag, file_name, **_kwargs) -> int:
        downloads.append(file_name)
        raise GitCodeHTTPStatusError(
            "GitCode download failed: HTTP 500",
            status_code=500,
            payload={
                "error_code": 429,
                "error_message": "the number of times the user invokes this api is too large",
            },
        )

    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.download_asset_to_file", quota_download
    )

    gh_rel = GitHubRelease(
        id=42,
        tag_name="v1.0.0",
        name="v1.0.0",
        body="",
        upload_url="https://uploads.github.com/repos/gh-org/repo/releases/42/assets{?name,label}",
        prerelease=False,
        assets=[],
    )
    gh_client = MagicMock()
    gh_client.list_releases.return_value = [gh_rel]
    gh_client.get_tag_commit_sha.return_value = "abc123"

    result = sync_repo_releases(
        _cfg(tmp_path),
        gh_user="gh-org",
        gh_repo="repo",
        gc_user="gc-org",
        gc_repo="repo",
        gh_client=gh_client,
    )

    # One quota rejection must stop the repo instead of retrying every asset.
    assert downloads == ["first.bin"]
    assert result.upload_failures == 0
    assert len(result.sync_errors) == 1
    assert "quota" in result.sync_errors[0].lower()
    assert result.has_problems is True


def test_sync_stops_later_tags_on_gitcode_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _release(tag: str, asset_name: str) -> SimpleNamespace:
        return SimpleNamespace(
            tag_name=tag,
            name=tag,
            body="",
            target_commitish="abc123",
            prerelease=False,
            assets=[
                {
                    "name": asset_name,
                    "browser_download_url": (
                        f"https://gitcode.com/gc-org/repo/-/releases/{tag}/downloads/{asset_name}"
                    ),
                }
            ],
        )

    def _tag(name: str) -> SimpleNamespace:
        return SimpleNamespace(
            name=name,
            commit=SimpleNamespace(sha="abc123", date=None),
            tagger=None,
        )

    gc_client = MagicMock()
    gc_client.releases.list.return_value = [
        _release("v1.0.0", "first.bin"),
        _release("v2.0.0", "later.bin"),
    ]
    gc_client.tags.list.return_value = [_tag("v2.0.0"), _tag("v1.0.0")]
    gc_client.__enter__.return_value = gc_client
    gc_client.__exit__.return_value = None
    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.GitCode",
        lambda **_kwargs: gc_client,
    )

    downloads: list[tuple[str, str]] = []

    def quota_download(_client, _dest, *, tag, file_name, **_kwargs) -> int:
        downloads.append((tag, file_name))
        raise GitCodeHTTPStatusError(
            "GitCode download failed: HTTP 500",
            status_code=500,
            payload={
                "error_code": 429,
                "error_message": "the number of times the user invokes this api is too large",
            },
        )

    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.download_asset_to_file", quota_download
    )

    def _gh_rel(tag: str, release_id: int) -> GitHubRelease:
        return GitHubRelease(
            id=release_id,
            tag_name=tag,
            name=tag,
            body="",
            upload_url=(
                f"https://uploads.github.com/repos/gh-org/repo/releases/{release_id}/assets{{?name,label}}"
            ),
            prerelease=False,
            assets=[],
        )

    gh_client = MagicMock()
    gh_client.list_releases.return_value = [_gh_rel("v1.0.0", 41), _gh_rel("v2.0.0", 42)]
    gh_client.get_tag_commit_sha.return_value = "abc123"

    result = sync_repo_releases(
        _cfg(tmp_path),
        gh_user="gh-org",
        gh_repo="repo",
        gc_user="gc-org",
        gc_repo="repo",
        gh_client=gh_client,
    )

    assert downloads == [("v1.0.0", "first.bin")]
    assert result.upload_failures == 0
    assert len(result.sync_errors) == 1
    assert "quota" in result.sync_errors[0].lower()
    assert result.has_problems is True


def test_sync_records_listing_quota_instead_of_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quota = GitCodeHTTPStatusError(
        "quota",
        status_code=500,
        payload={
            "error_code": 429,
            "error_message": "the number of times the user invokes this api is too large",
        },
    )

    gc_client = MagicMock()
    gc_client.releases.list.side_effect = quota
    gc_client.__enter__.return_value = gc_client
    gc_client.__exit__.return_value = None
    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.GitCode",
        lambda **_kwargs: gc_client,
    )

    gh_client = MagicMock()
    gh_client.list_releases.return_value = []

    result = sync_repo_releases(
        _cfg(tmp_path),
        gh_user="gh-org",
        gh_repo="repo",
        gc_user="gc-org",
        gc_repo="repo",
        gh_client=gh_client,
    )

    assert result.has_problems is True
    assert len(result.sync_errors) == 1
    assert "quota" in result.sync_errors[0].lower()
    assert "gc-org/repo" in result.sync_errors[0]


def test_sync_records_listing_gitcode_500_instead_of_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gc_client = MagicMock()
    gc_client.releases.list.side_effect = GitCodeHTTPStatusError(
        "boom", status_code=500, payload={"message": "internal"}
    )
    gc_client.__enter__.return_value = gc_client
    gc_client.__exit__.return_value = None
    monkeypatch.setattr(
        "bot5_release_sync.sync_releases.GitCode",
        lambda **_kwargs: gc_client,
    )

    result = sync_repo_releases(
        _cfg(tmp_path),
        gh_user="gh-org",
        gh_repo="repo",
        gc_user="gc-org",
        gc_repo="repo",
        gh_client=MagicMock(),
    )

    assert result.has_problems is True
    assert result.sync_errors
    assert "API error" in result.sync_errors[0]
