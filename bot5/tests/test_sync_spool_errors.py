"""sync_repo_releases should record spool OSError instead of aborting the repo."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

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
