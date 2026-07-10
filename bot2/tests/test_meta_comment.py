from bot2_ci_writeback.metadata import META_SYNC_COMMENT, latest_meta_comment_sha, parse_mirror_body


def test_latest_meta_comment_sha_picks_newest() -> None:
    comments = [
        {
            "created_at": "2026-01-01T00:00:00Z",
            "body": (
                f"{META_SYNC_COMMENT}\n"
                "<!-- bot1-mirror-meta -->\n"
                "github_pr: 1\n"
                "github_repo: org/repo\n"
                "head_sha: aaa000000000000000000000000000000000000\n"
                "base_branch: main\n"
                "<!-- /bot1-mirror-meta -->"
            ),
        },
        {
            "created_at": "2026-01-02T00:00:00Z",
            "body": (
                f"{META_SYNC_COMMENT}\n"
                "<!-- bot1-mirror-meta -->\n"
                "github_pr: 1\n"
                "github_repo: org/repo\n"
                "head_sha: bbb111111111111111111111111111111111111\n"
                "base_branch: main\n"
                "<!-- /bot1-mirror-meta -->"
            ),
        },
    ]

    assert latest_meta_comment_sha(comments) == "bbb111111111111111111111111111111111111"


def test_latest_meta_comment_sha_ignores_non_sync_comments() -> None:
    comments = [{"created_at": "2026-01-01T00:00:00Z", "body": "<!-- bot1-mirror-meta -->\nhead_sha: abc"}]
    assert latest_meta_comment_sha(comments) is None


def test_parse_mirror_body_from_sync_comment() -> None:
    body = (
        f"{META_SYNC_COMMENT}\n"
        "Mirror metadata sync @ abc1234\n\n"
        "<!-- bot1-mirror-meta -->\n"
        "github_pr: 27\n"
        "github_repo: openJiuwen-ai/test-sync\n"
        "head_sha: abc1234567890abcdef1234567890abcdef1234\n"
        "base_branch: develop\n"
        "<!-- /bot1-mirror-meta -->"
    )
    meta = parse_mirror_body(body)
    assert meta is not None
    assert meta.github_pr == 27
    assert meta.head_sha.startswith("abc1234")
