from bot1_pr_mirror.naming import mirror_branch_name, mirror_pr_title


def test_mirror_branch_is_stable_per_github_pr() -> None:
    branch = mirror_branch_name(123, "abc123def4567890abcdef1234567890abcdef12")
    assert branch == "github-pr-123"


def test_different_sha_reuses_same_branch() -> None:
    a = mirror_branch_name(123, "abc123def4567890abcdef1234567890abcdef12")
    b = mirror_branch_name(123, "fedcba0987654321fedcba0987654321fedcba09")
    assert a == b == "github-pr-123"


def test_mirror_pr_title() -> None:
    title = mirror_pr_title(github_repo="acme/demo", github_pr=123, head_sha="abcdef123456")
    assert title == "[mirror] acme/demo#123"
    assert "abcdef1" not in title

    titled = mirror_pr_title(
        github_repo="acme/demo",
        github_pr=123,
        head_sha="abcdef123456",
        github_pr_title="Fix the widget",
    )
    assert titled == "[mirror] acme/demo#123: Fix the widget"
