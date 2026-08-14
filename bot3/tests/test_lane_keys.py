"""Tests for Bot3 webhook lane key stability."""

from __future__ import annotations

from pathlib import Path

from bot3_issue_sync.events import IssueOpened
from bot3_issue_sync.field_sync import issue_field_fingerprint
from bot3_issue_sync.github_events import GitHubIssueOpened
from bot3_issue_sync.lane_keys import (
    canonical_pair_key,
    github_issue_key,
    resolve_gitcode_lane_key,
    resolve_github_lane_key,
)
from bot3_issue_sync.state import IssueMapping, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget
from shared.config.repo_aliases import build_repo_aliases


def test_github_lane_key_stable_with_or_without_mapping(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "s.json")
    event = GitHubIssueOpened(
        github_repo="openJiuwen-ai/test-sync",
        github_issue_number=88,
        title="t",
        body="b",
        html_url="https://github.com/x",
        actor_login="user",
        delivery_id="d1",
        labels=("bug",),
        issue_type="Bug-Report",
        state="open",
    )
    assert resolve_github_lane_key(store, event) == github_issue_key(
        "openJiuwen-ai/test-sync", 88
    )
    store.put_issue(
        IssueMapping(
            gitcode_repo="openJiuwen/test-sync",
            gitcode_issue_number=30,
            github_repo="openJiuwen-ai/test-sync",
            github_issue_number=88,
        )
    )
    # Mapping must not switch the lane (accept-time snapshot race).
    assert resolve_github_lane_key(store, event) == github_issue_key(
        "openJiuwen-ai/test-sync", 88
    )


def test_issue_field_fingerprint_stable_and_order_independent() -> None:
    a = issue_field_fingerprint(
        labels=["bug", "priority/unspecified"],
        priority="未指定",
        issue_type="Bug-Report",
    )
    b = issue_field_fingerprint(
        labels=["priority/unspecified", "bug"],
        priority="1",  # same canonical unspecified
        issue_type="Bug-Report",
    )
    assert a == b
    c = issue_field_fingerprint(
        labels=["bug"],
        priority="未指定",
        issue_type="Experience-Feedback",
    )
    assert a != c


def test_lane_keys_canonicalize_former_repo_names(tmp_path: Path) -> None:
    entries = {
        "gh/new": MirrorTarget("gc", "new"),
    }
    store = StateStore(
        tmp_path / "s.json",
        mirror_map=MirrorMap(
            entries=entries,
            aliases=build_repo_aliases(
                entries=entries,
                default=None,
                raw="gh/old=gh/new gc/old=gc/new",
            ),
        ),
    )
    gitcode_event = IssueOpened(
        gitcode_repo="gc/old",
        gitcode_issue_number=1,
        gitcode_issue_id="1",
        title="t",
        body="b",
        html_url="https://gitcode.com/x",
        delivery_id="d1",
    )
    assert resolve_gitcode_lane_key(store, gitcode_event) == canonical_pair_key(
        "gc/new", 1
    )
    github_event = GitHubIssueOpened(
        github_repo="gh/old",
        github_issue_number=10,
        title="t",
        body="b",
        html_url="https://github.com/x",
        actor_login="user",
        delivery_id="d1",
        labels=("bug",),
        issue_type="Bug-Report",
        state="open",
    )
    assert resolve_github_lane_key(store, github_event) == github_issue_key(
        "gh/new", 10
    )
