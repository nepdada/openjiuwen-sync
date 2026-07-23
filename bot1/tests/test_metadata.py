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


def test_merge_mirror_body_metadata_preserves_related_issues_and_author_link() -> None:
    from bot1_pr_mirror.metadata import merge_mirror_body_metadata

    current = """<!-- bot1-mirror-meta -->
github_pr: 73
head_repo: openJiuwen-ai/test-sync
head_ref: feat
head_sha: oldsha000000000000000000000000000000000000
base_repo: openJiuwen-ai/test-sync
base_ref: main
github_repo: openJiuwen-ai/test-sync
base_branch: main
github_user: uvoooooo
<!-- /bot1-mirror-meta -->

GitHub author: [@uvoooooo](https://gitcode.com/uvoooooo)

GitHub PR: mock code for PR & issue links — https://github.com/openJiuwen-ai/test-sync/pull/73

abc

<!-- bot1-related-issues -->
Linked Closing Issues:
- [#24](https://gitcode.com/openJiuwen/test-sync/issues/24)
<!-- /bot1-related-issues -->
"""
    template = build_mirror_body(
        github_pr=73,
        head_repo="openJiuwen-ai/test-sync",
        head_ref="feat",
        head_sha="newsha111111111111111111111111111111111111",
        base_repo="openJiuwen-ai/test-sync",
        base_ref="main",
        github_user="uvoooooo",
        extra="GitHub PR: mock — https://github.com/openJiuwen-ai/test-sync/pull/73",
    )
    merged = merge_mirror_body_metadata(current, template)
    assert "head_sha: newsha111111111111111111111111111111111111" in merged
    assert "[@uvoooooo](https://gitcode.com/uvoooooo)" in merged
    assert "\nabc\n" in merged or merged.rstrip().endswith("abc") or "abc" in merged
    assert "<!-- bot1-related-issues -->" in merged
    assert "#24" in merged
    # Must not have replaced the markdown author with the plain template form.
    assert "GitHub author: @uvoooooo\n" not in merged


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
