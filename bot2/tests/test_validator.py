from unittest.mock import MagicMock

from bot2_ci_writeback.validator import HeadShaValidator


def test_stale_when_sha_mismatch() -> None:
    github = MagicMock()
    github.current_head_sha.return_value = "deadbeef" * 5
    result = HeadShaValidator(github).validate(
        github_repo="acme/demo",
        github_pr=1,
        mirror_head_sha="abc123" * 5 + "ab",
    )
    assert result.stale is True
    assert result.reason == "head_sha_mismatch"


def test_fresh_when_sha_matches() -> None:
    sha = "abc123" * 5 + "ab"
    github = MagicMock()
    github.current_head_sha.return_value = sha
    result = HeadShaValidator(github).validate(
        github_repo="acme/demo",
        github_pr=1,
        mirror_head_sha=sha,
    )
    assert result.stale is False
