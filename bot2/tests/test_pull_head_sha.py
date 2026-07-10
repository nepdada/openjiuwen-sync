from bot2_ci_writeback.metadata import pull_head_sha


def test_pull_head_sha_reads_nested_head() -> None:
    assert pull_head_sha({"head": {"sha": "abc1234567890abcdef1234567890abcdef12345678"}}) == (
        "abc1234567890abcdef1234567890abcdef12345678"
    )


def test_pull_head_sha_reads_top_level_head_sha() -> None:
    assert pull_head_sha({"head_sha": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"}) == (
        "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
    )
