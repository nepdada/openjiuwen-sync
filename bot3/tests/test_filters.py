from bot3_issue_sync.filters import is_github_pull_request_issue


def test_pr_as_issue_filter() -> None:
    assert is_github_pull_request_issue({"pull_request": {"url": "x"}}) is True
    assert is_github_pull_request_issue({"title": "x"}) is False


def test_pr_filter_empty_pull_request() -> None:
    assert is_github_pull_request_issue({"pull_request": None}) is True

