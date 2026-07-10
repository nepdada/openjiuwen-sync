from bot1_pr_mirror.metadata import build_mirror_body, parse_mirror_body


def test_metadata_roundtrip() -> None:
    body = build_mirror_body(
        github_pr=123,
        head_repo="alice/demo",
        head_ref="feature-x",
        head_sha="abc123",
        base_repo="acme/demo",
        base_ref="main",
        base_sha="def456",
    )
    meta = parse_mirror_body(body)
    assert meta is not None
    assert meta.github_pr == 123
    assert meta.github_repo == "acme/demo"
    assert meta.base_repo == "acme/demo"
    assert meta.head_repo == "alice/demo"
    assert meta.head_ref == "feature-x"
    assert meta.head_sha == "abc123"
    assert meta.base_branch == "main"
    assert meta.base_ref == "main"
    assert meta.base_sha == "def456"
    assert "head_repo: alice/demo" in body
    assert "base_repo: acme/demo" in body
    assert "github_repo: acme/demo" in body
    assert "base_branch: main" in body
    assert "base_sha: def456" in body


def test_metadata_includes_github_user() -> None:
    body = build_mirror_body(
        github_pr=123,
        head_repo="alice/demo",
        head_ref="feature-x",
        head_sha="abc123",
        base_repo="acme/demo",
        base_ref="main",
        github_user="alice",
    )
    meta = parse_mirror_body(body)
    assert meta is not None
    assert meta.github_user == "alice"
    assert "github_user: alice" in body
    assert "GitHub author: @alice" in body


def test_parse_legacy_metadata_without_explicit_repos() -> None:
    body = """<!-- bot1-mirror-meta -->
github_pr: 123
github_repo: acme/demo
head_sha: abc123def4567890abcdef1234567890abcdef12
base_branch: main
<!-- /bot1-mirror-meta -->
"""
    meta = parse_mirror_body(body)
    assert meta is not None
    assert meta.base_repo == "acme/demo"
    assert meta.head_repo == "acme/demo"
    assert meta.base_ref == "main"
