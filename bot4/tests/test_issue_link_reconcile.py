"""Bot4 bidirectional issue-link reconcile orchestration tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from bot4_pr_sync.issue_link_io import (
    ensure_github_related_issues_block,
    ensure_gitcode_related_issues_block,
)
from bot4_pr_sync.issue_link_reconcile import IssueLinkReconciler
from bot4_pr_sync.state import PrMapping, StateStore
from shared.issue_links import NEUTRAL_FENCE_MARKERS, render_related_issues_block


def _write_bot3_state(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "issues": {
                    "openJiuwen/test-sync#20": {
                        "gitcode_repo": "openJiuwen/test-sync",
                        "gitcode_issue_number": 20,
                        "github_repo": "openJiuwen-ai/test-sync",
                        "github_issue_number": 10,
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def test_ensure_github_removes_legacy_related_issue_line() -> None:
    github = MagicMock()
    github.get_pull_request.return_value = {
        "body": "Related issue: Fixes #10\n\nSome description\n",
    }

    result = ensure_github_related_issues_block(
        github,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=80,
        pairs=[(10, 20)],
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
    )

    assert result is not None
    written_body = github.update_pull_request.call_args.kwargs["body"]
    assert "Related issue: Fixes #10" not in written_body
    assert NEUTRAL_FENCE_MARKERS.start in written_body
    assert "Fixes #10" in written_body
    assert "Some description" in written_body


def test_ensure_gitcode_removes_legacy_related_issue_line() -> None:
    legacy_line = (
        "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)"
    )
    gitcode = MagicMock()
    gitcode.pulls.get.return_value = SimpleNamespace(
        body=f"{legacy_line}\n\nSome description\n",
    )

    result = ensure_gitcode_related_issues_block(
        gitcode,
        owner="openJiuwen",
        repo="test-sync",
        pr_number=69,
        pairs=[(10, 20)],
        github_repo="openJiuwen-ai/test-sync",
    )

    assert result is not None
    written_body = gitcode.pulls.update.call_args.kwargs["body"]
    assert legacy_line not in written_body
    assert "Related issue: [#20]" not in written_body
    assert NEUTRAL_FENCE_MARKERS.start in written_body
    assert "[#20]" in written_body
    assert "Some description" in written_body


def test_reconcile_adds_mapped_pair_to_both_bodies(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(bot3_path)

    store = StateStore(tmp_path / "bot4-pr-state.json")
    mapping = PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=69,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=80,
        github_branch="sync/pr-69",
    )
    store.upsert_mapping(mapping)

    github = MagicMock()
    github.get_pr_state.return_value = "open"
    github.get_pull_request.return_value = {"body": ""}
    github.fetch_closing_issue_numbers_graphql.return_value = []

    gitcode = MagicMock()
    gitcode.pulls.list_issues.return_value = [SimpleNamespace(number=20)]
    gitcode.pulls.get.return_value = SimpleNamespace(body="")

    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=bot3_path,
    )

    updated = reconciler.reconcile(mapping)

    assert updated.known_pairs == [(10, 20)]

    written_github_body = github.update_pull_request.call_args.kwargs["body"]
    assert NEUTRAL_FENCE_MARKERS.start in written_github_body
    assert "Fixes #10" in written_github_body

    written_gitcode_body = gitcode.pulls.update.call_args.kwargs["body"]
    assert NEUTRAL_FENCE_MARKERS.start in written_gitcode_body
    assert "[#20]" in written_gitcode_body

    persisted = store.get_mapping("openJiuwen/test-sync", 69)
    assert persisted is not None
    assert persisted.known_pairs == [(10, 20)]


def test_reconcile_tombstones_gitcode_unlink(tmp_path: Path) -> None:
    bot3_path = tmp_path / "bot3-issue-state.json"
    _write_bot3_state(bot3_path)

    github_body = render_related_issues_block(
        side="github",
        pairs=[(10, 20)],
        github_repo="openJiuwen-ai/test-sync",
        gitcode_owner="openJiuwen",
        gitcode_repo="test-sync",
        markers=NEUTRAL_FENCE_MARKERS,
    )

    store = StateStore(tmp_path / "bot4-pr-state.json")
    mapping = PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=69,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=80,
        github_branch="sync/pr-69",
        known_pairs=[(10, 20)],
    )
    store.upsert_mapping(mapping)

    github = MagicMock()
    github.get_pr_state.return_value = "open"
    github.get_pull_request.return_value = {"body": github_body}
    # GitHub still has this closing issue natively/managed.
    github.fetch_closing_issue_numbers_graphql.return_value = [10]

    gitcode = MagicMock()
    # GitCode has neither native nor managed association for issue 20.
    gitcode.pulls.list_issues.return_value = []
    gitcode.pulls.get.return_value = SimpleNamespace(body="")

    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=bot3_path,
    )

    updated = reconciler.reconcile(mapping)

    assert updated.known_pairs == []
    assert len(updated.tombstones) == 1
    tombstone = updated.tombstones[0]
    assert tombstone["github_issue"] == 10
    assert tombstone["gitcode_issue"] == 20
    assert tombstone["removed_by"] == "gitcode"

    written_github_body = github.update_pull_request.call_args.kwargs["body"]
    assert "Fixes #10" not in written_github_body

    # GitCode body had no fence and desired pairs are empty — no write needed.
    gitcode.pulls.update.assert_not_called()

    persisted = store.get_mapping("openJiuwen/test-sync", 69)
    assert persisted is not None
    assert persisted.known_pairs == []


def test_reconcile_drops_mapping_when_github_pr_merged(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    mapping = PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=67,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=75,
        github_branch="sync/pr-67",
    )
    store.upsert_mapping(mapping)

    github = MagicMock()
    github.get_pr_state.return_value = "merged"
    gitcode = MagicMock()

    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=tmp_path / "missing-bot3.json",
    )
    reconciler.reconcile(mapping)

    kept = store.get_mapping("openJiuwen/test-sync", 67)
    assert kept is not None
    assert kept.status == "merged"
    assert kept.github_pr == 75
    github.get_pull_request.assert_not_called()
    gitcode.pulls.get.assert_not_called()


def test_reconcile_drop_is_idempotent_when_mapping_already_gone(
    tmp_path: Path, capsys
) -> None:
    store = StateStore(tmp_path / "bot4-pr-state.json")
    mapping = PrMapping(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=67,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=76,
        github_branch="sync/pr-67",
    )
    # Not inserted into store — simulates a stale in-memory object after delete.
    github = MagicMock()
    github.get_pr_state.return_value = "closed"
    gitcode = MagicMock()

    reconciler = IssueLinkReconciler(
        github=github,
        gitcode=gitcode,
        store=store,
        bot3_state_file=None,
    )
    reconciler.reconcile(mapping)
    out = capsys.readouterr().out
    assert "dropped mapping" not in out
