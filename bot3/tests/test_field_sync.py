from bot3_issue_sync.field_sync import github_issue_fields


def test_no_gitcode_fields_means_no_sync() -> None:
    labels, native_type = github_issue_fields(
        labels=None, priority=None, issue_type=None
    )
    assert labels is None
    assert native_type is None


def test_labels_pass_through() -> None:
    labels, native_type = github_issue_fields(
        labels=("api", "urgent"), priority=None, issue_type=None
    )
    assert labels == ["api", "urgent"]
    assert native_type is None


def test_priority_becomes_english_namespaced_label() -> None:
    labels, _ = github_issue_fields(labels=("api",), priority="严重", issue_type=None)
    assert labels == ["api", "priority/major"]


def test_priority_maps_to_english_labels() -> None:
    for raw, expected in [
        ("0", "hint"),
        ("1", "normal"),
        ("2", "major"),
        ("3", "critical"),
        ("提示", "hint"),
        ("一般", "normal"),
        ("严重", "major"),
        ("致命", "critical"),
        ("Major", "major"),
        ("critical", "critical"),
    ]:
        labels, _ = github_issue_fields(labels=(), priority=raw, issue_type=None)
        assert labels == [f"priority/{expected}"], raw


def test_issue_type_passes_through_as_native_name() -> None:
    for raw in ("Bug", "Feature", "Task", "缺陷", "安全漏洞", "需求"):
        labels, native_type = github_issue_fields(
            labels=(), priority=None, issue_type=raw
        )
        assert native_type == raw
        assert labels == []


def test_issue_type_does_not_become_a_label() -> None:
    labels, native_type = github_issue_fields(
        labels=("api",), priority=None, issue_type="安全漏洞"
    )
    assert native_type == "安全漏洞"
    assert labels == ["api"]


def test_empty_present_fields_clear_labels() -> None:
    """GitCode says no labels/priority: mirror that as an explicit empty set."""
    labels, native_type = github_issue_fields(
        labels=(), priority=None, issue_type=None
    )
    assert labels == []
    assert native_type is None
