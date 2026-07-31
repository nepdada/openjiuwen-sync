"""Regression tests for shared-PVC state refresh (prod + studio)."""

from __future__ import annotations

from pathlib import Path

from bot3_issue_sync.state import IssueMapping, StateStore


def test_get_issue_by_github_sees_peer_process_save(tmp_path: Path) -> None:
    path = tmp_path / "shared.json"
    a = StateStore(path, reload_on_save=True)
    b = StateStore(path, reload_on_save=True)
    a.put_issue(
        IssueMapping(
            gitcode_repo="gc/repo",
            gitcode_issue_number=1,
            github_repo="gh/repo",
            github_issue_number=10,
        )
    )
    a.save()
    assert b.get_issue_by_github("gh/repo", 10) is not None
    assert b.seen_delivery("x") is False
    a.mark_delivery("d-shared")
    a.save()
    assert b.seen_delivery("d-shared") is True


def test_mark_pending_done_survives_reload_on_save(tmp_path: Path) -> None:
    """Done pendings must not be resurrected from disk during merge-on-save."""
    from bot3_issue_sync.state import PendingWebhook

    path = tmp_path / "shared.json"
    store = StateStore(path, reload_on_save=True)
    pending = PendingWebhook(
        pending_id="p1",
        source="gitcode",
        lane_key="issue_pair:gc/repo#1",
        delivery_id="d1",
        status="scheduled",
    )
    store.add_pending_webhook(pending)
    store.save()
    assert store.pending_count() == 1
    store.mark_pending_done("p1")
    store.save()
    assert store.pending_count() == 0
    reloaded = StateStore(path, reload_on_save=True)
    assert reloaded.pending_count() == 0
