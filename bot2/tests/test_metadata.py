from bot2_ci_writeback.metadata import parse_mirror_body

META_BLOCK = """<!-- bot1-mirror-meta -->
github_pr: 123
github_repo: acme/demo
head_sha: abc123def4567890abcdef1234567890abcdef12
base_branch: main
<!-- /bot1-mirror-meta -->

GitHub PR mirror for CodeArts CI.
"""


def test_parse_mirror_metadata() -> None:
    meta = parse_mirror_body(META_BLOCK)
    assert meta is not None
    assert meta.github_pr == 123
    assert meta.github_repo == "acme/demo"
    assert meta.head_sha.startswith("abc123")
    assert meta.base_sha == ""


def test_parse_mirror_metadata_with_base_sha() -> None:
    body = META_BLOCK.replace(
        "base_branch: main",
        "base_branch: main\nbase_sha: 2222222222222222222222222222222222222222",
    )
    meta = parse_mirror_body(body)
    assert meta is not None
    assert meta.base_sha.startswith("222222")
