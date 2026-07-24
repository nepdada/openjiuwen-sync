"""Tests for Bot1 Bot4 sync PR skip filter."""

from __future__ import annotations

from bot1_pr_mirror.bot4_sync_filter import (
    is_bot4_sync_event,
    is_probable_bot4_sync_pr,
)
from bot1_pr_mirror.models.events import PullRequestEvent
from shared.bot4_pr_sync import format_bot4_meta


def _event(*, body: str = "", labels: tuple[str, ...] = (), head_ref: str = "feature") -> PullRequestEvent:
    return PullRequestEvent(
        action="opened",
        delivery_id="d",
        github_pr=1,
        head_repo="openjiuwenai/test-sync",
        head_ref=head_ref,
        head_sha="a" * 40,
        base_repo="openJiuwen-ai/test-sync",
        base_ref="main",
        base_sha="b" * 40,
        merged=False,
        pr_title="t",
        pr_url="https://example.com",
        github_user="user",
        pr_body=body,
        labels=labels,
    )


def test_detects_bot4_meta_in_body() -> None:
    body = format_bot4_meta(
        gitcode_repo="openJiuwen/test-sync",
        gitcode_mr=1,
        github_repo="openJiuwen-ai/test-sync",
        github_pr=2,
        github_branch="sync/pr-1",
    )
    assert is_probable_bot4_sync_pr(pr_body=body) is True


def test_detects_sync_managed_label() -> None:
    assert is_probable_bot4_sync_pr(labels=("sync-managed",)) is True


def test_does_not_skip_on_branch_name_alone() -> None:
    # Humans may use sync/pr-* branch names; do not treat that as Bot4.
    # Bot1 only keys off meta / sync-managed label (event.head_ref is ignored).
    assert is_bot4_sync_event(
        type("Cfg", (), {"skip_bot4_sync_prs": True, "bot4_sync_managed_label": "sync-managed"})(),
        _event(head_ref="sync/pr-70"),
    ) is False
    assert is_probable_bot4_sync_pr(pr_body="", labels=()) is False
    assert is_probable_bot4_sync_pr(pr_body="normal PR", labels=("enhancement",)) is False


def test_event_skip_honors_config() -> None:
    class Cfg:
        skip_bot4_sync_prs = True
        bot4_sync_managed_label = "sync-managed"

    event = _event(labels=("sync-managed",))
    assert is_bot4_sync_event(Cfg(), event) is True  # type: ignore[arg-type]

    class Off:
        skip_bot4_sync_prs = False
        bot4_sync_managed_label = "sync-managed"

    assert is_bot4_sync_event(Off(), event) is False  # type: ignore[arg-type]
