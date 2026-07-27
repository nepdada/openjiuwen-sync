from bot3_issue_sync.field_sync import (
    github_issue_fields,
    gitcode_issue_fields_from_github,
)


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
        ("1", "unspecified"),
        ("2", "major"),
        ("3", "hint"),
        ("4", "normal"),
        ("5", "critical"),
        ("提示", "hint"),
        ("一般", "normal"),
        ("严重", "major"),
        ("致命", "critical"),
        ("未指定", "unspecified"),
        ("不指定", "unspecified"),
        ("Major", "major"),
        ("critical", "critical"),
    ]:
        labels, _ = github_issue_fields(labels=(), priority=raw, issue_type=None)
        assert labels == [f"priority/{expected}"], raw


def test_unknown_numeric_priority_is_ignored() -> None:
    """Opaque GitCode ids outside the known 1–5 map must not become labels."""
    labels, _ = github_issue_fields(labels=("api",), priority="9", issue_type=None)
    assert labels == ["api"]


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


def test_reverse_priority_label_to_chinese_name() -> None:
    labels, itype, pname = gitcode_issue_fields_from_github(
        labels=["api", "priority/normal"], issue_type="需求"
    )
    assert labels == ["api"]
    assert pname == "一般"
    assert itype == "需求"


def test_reverse_priority_labels_map_to_chinese_names() -> None:
    cases = {
        "priority/unspecified": "未指定",
        "priority/hint": "提示",
        "priority/normal": "一般",
        "priority/major": "严重",
        "priority/critical": "致命",
    }
    for label, expected in cases.items():
        labels, _, pname = gitcode_issue_fields_from_github(
            labels=[label], issue_type=None
        )
        assert pname == expected, label
        # Priority-only must not become PUT [] (wipes ordinary GitCode labels).
        assert labels is None, label


def test_reverse_priority_only_mixed_with_ordinary_keeps_ordinary() -> None:
    labels, _, pname = gitcode_issue_fields_from_github(
        labels=["sig/jiuwenswarm", "priority/unspecified"], issue_type=None
    )
    assert labels == ["sig/jiuwenswarm"]
    assert pname == "未指定"


def test_reverse_passes_github_issue_type_through_unchanged() -> None:
    _, itype, _ = gitcode_issue_fields_from_github(labels=[], issue_type="Bug")
    assert itype == "Bug"
