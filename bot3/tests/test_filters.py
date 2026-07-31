from bot3_issue_sync.filters import (
    DEFAULT_SKIP_ISSUE_TYPES,
    is_github_pull_request_issue,
    is_security_hole_flag,
    is_security_issue,
    is_skipped_issue_type,
    normalize_issue_type,
)


def test_pr_as_issue_filter() -> None:
    assert is_github_pull_request_issue({"pull_request": {"url": "x"}}) is True
    assert is_github_pull_request_issue({"title": "x"}) is False


def test_pr_filter_empty_pull_request() -> None:
    assert is_github_pull_request_issue({"pull_request": None}) is True


def test_normalize_issue_type_collapses_separators() -> None:
    assert normalize_issue_type("Security-Bug") == "security bug"
    assert normalize_issue_type("security_bug") == "security bug"
    assert normalize_issue_type("  security   bug ") == "security bug"
    assert normalize_issue_type("安全漏洞") == "安全漏洞"


def test_default_skip_covers_security_bug_variants() -> None:
    assert is_skipped_issue_type("Security-Bug") is True
    assert is_skipped_issue_type("security bug") is True
    assert is_skipped_issue_type("security-bug") is True
    assert is_skipped_issue_type("安全漏洞") is True
    assert is_skipped_issue_type("bug") is False
    assert is_skipped_issue_type(None) is False
    assert is_skipped_issue_type("") is False


def test_custom_skip_list_overrides_default() -> None:
    assert is_skipped_issue_type("Security-Bug", frozenset({"安全漏洞"})) is False
    assert is_skipped_issue_type("安全漏洞", frozenset({"安全漏洞"})) is True
    assert DEFAULT_SKIP_ISSUE_TYPES >= {"安全漏洞", "Security-Bug", "security bug"}


def test_security_hole_flag_truthy_values() -> None:
    assert is_security_hole_flag(True) is True
    assert is_security_hole_flag("true") is True
    assert is_security_hole_flag("1") is True
    assert is_security_hole_flag("yes") is True
    assert is_security_hole_flag(False) is False
    assert is_security_hole_flag("false") is False
    assert is_security_hole_flag(None) is False


def test_is_security_issue_or_conditions() -> None:
    assert is_security_issue(issue_type="需求", security_hole=True) is True
    assert is_security_issue(issue_type="Security-Bug", security_hole=False) is True
    assert is_security_issue(
        issue_type="需求", visibility_reason="confidential"
    ) is True
    assert is_security_issue(issue_type="需求", visibility_reason="public") is False
    assert is_security_issue(issue_type="需求", security_hole=False) is False
    # Empty type skip list still honors security_hole / confidential.
    assert is_security_issue(
        issue_type="Security-Bug",
        skip_types=frozenset(),
        security_hole=True,
    ) is True
    assert is_security_issue(
        issue_type="Security-Bug",
        skip_types=frozenset(),
        security_hole=False,
    ) is False
