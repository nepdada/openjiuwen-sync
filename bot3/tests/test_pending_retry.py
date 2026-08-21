"""Tests for deferred pending retry backoff and mirror-based ownership."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot3_issue_sync.pending_owner import is_local_pending
from bot3_issue_sync.pending_retry import (
    deferred_retry_delay_seconds,
    rate_limit_wait_exhausted,
    should_schedule_retry_wake,
)
from bot3_issue_sync.state import PendingWebhook, StateStore
from shared.config.mirror_map import MirrorMap, MirrorTarget


def test_deferred_retry_delay_scales_and_caps() -> None:
    assert deferred_retry_delay_seconds(1, base_seconds=1, max_seconds=60) == 1
    assert deferred_retry_delay_seconds(2, base_seconds=1, max_seconds=60) == 2
    assert deferred_retry_delay_seconds(3, base_seconds=1, max_seconds=60) == 4
    assert deferred_retry_delay_seconds(10, base_seconds=1, max_seconds=60) == 60


def test_retry_wake_skipped_when_periodic_drain_covers_the_wait() -> None:
    assert should_schedule_retry_wake(5, drain_interval_seconds=10) is True
    assert should_schedule_retry_wake(10, drain_interval_seconds=10) is True
    assert should_schedule_retry_wake(3600, drain_interval_seconds=10) is False
    assert should_schedule_retry_wake(3600, drain_interval_seconds=0) is True


def test_rate_limit_wait_has_a_ceiling() -> None:
    now = datetime.now(timezone.utc)
    three_days = 3 * 24 * 3600

    fresh = (now - timedelta(hours=2)).isoformat()
    assert rate_limit_wait_exhausted(fresh, max_wait_seconds=three_days, now=now) is False

    stale = (now - timedelta(days=4)).isoformat()
    assert rate_limit_wait_exhausted(stale, max_wait_seconds=three_days, now=now) is True

    # 0 disables the ceiling (wait out the quota forever).
    assert rate_limit_wait_exhausted(stale, max_wait_seconds=0, now=now) is False

    # Unmeasurable age must not drop the webhook.
    assert rate_limit_wait_exhausted("", max_wait_seconds=three_days, now=now) is False
    assert (
        rate_limit_wait_exhausted("not-a-date", max_wait_seconds=three_days, now=now)
        is False
    )

    # Naive timestamps from older state files are read as UTC.
    naive = (now - timedelta(days=4)).replace(tzinfo=None).isoformat()
    assert rate_limit_wait_exhausted(naive, max_wait_seconds=three_days, now=now) is True


def test_rate_limit_requeue_survives_reload_on_save_merge(tmp_path: Path) -> None:
    """Prod merges on save and prefers the higher ``attempts`` row.

    A rate-limit requeue must not lose its long ``next_retry_at`` (that would
    hammer an exhausted quota) and must not count toward abandon.
    """
    path = tmp_path / "shared.json"
    store = StateStore(path, reload_on_save=True)
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="p1",
            source="gitcode",
            lane_key="issue_pair:openJiuwen/test-sync#1",
            delivery_id="d1",
            payload={"project": {"path_with_namespace": "openJiuwen/test-sync"}},
        )
    )
    store.save()
    # A concurrent drain / peer save can persist the bumped attempt before the
    # worker classifies the failure.
    store.bump_pending_attempt("p1")
    store.save()

    store.mark_pending_rate_limited("p1")
    store.requeue_pending("p1", delay_seconds=3600)
    store.save()

    item = StateStore(path).get_pending_webhook("p1")
    assert item is not None
    assert item.next_retry_at, "1-hour quota window must survive the merge"
    retry_at = datetime.fromisoformat(item.next_retry_at)
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    assert retry_at > datetime.now(timezone.utc) + timedelta(seconds=1800)
    assert item.attempts - item.rate_limited_attempts == 0


def test_requeue_pending_sets_next_retry_at(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "s.json")
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="p1",
            source="gitcode",
            lane_key="issue_pair:gc/repo#1",
            delivery_id="d1",
            status="scheduled",
            attempts=2,
        )
    )
    store.requeue_pending("p1", delay_seconds=30)
    item = store.get_pending_webhook("p1")
    assert item is not None
    assert item.status == "pending"
    assert item.next_retry_at
    retry_at = datetime.fromisoformat(item.next_retry_at)
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    assert retry_at > datetime.now(timezone.utc) + timedelta(seconds=20)
    assert store.pending_is_ready(item) is False

    item.next_retry_at = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    ).isoformat()
    assert store.pending_is_ready(item) is True


def test_pending_attributed_by_mirror_map_only() -> None:
    studio_map = MirrorMap(
        entries={"openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync")}
    )
    prod_map = MirrorMap(
        entries={"openJiuwen-ai/prod": MirrorTarget("openJiuwen", "prod")}
    )
    studio_pending = PendingWebhook(
        pending_id="s1",
        source="gitcode",
        lane_key="issue_pair:openJiuwen/test-sync#1",
        payload={"project": {"path_with_namespace": "openJiuwen/test-sync"}},
    )
    prod_pending = PendingWebhook(
        pending_id="p1",
        source="gitcode",
        lane_key="issue_pair:openJiuwen/prod#1",
        payload={"project": {"path_with_namespace": "openJiuwen/prod"}},
    )
    assert is_local_pending(studio_pending, mirror_map=studio_map) is True
    assert is_local_pending(studio_pending, mirror_map=prod_map) is False
    assert is_local_pending(prod_pending, mirror_map=prod_map) is True
    assert is_local_pending(prod_pending, mirror_map=studio_map) is False


def test_list_open_pendings_filters_by_mirror(tmp_path: Path) -> None:
    path = tmp_path / "shared.json"
    store = StateStore(path)
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="studio-1",
            source="gitcode",
            lane_key="issue_pair:openJiuwen/test-sync#1",
            payload={"project": {"path_with_namespace": "openJiuwen/test-sync"}},
        )
    )
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="prod-1",
            source="gitcode",
            lane_key="issue_pair:openJiuwen/prod#1",
            payload={"project": {"path_with_namespace": "openJiuwen/prod"}},
        )
    )
    store.save()
    studio_map = MirrorMap(
        entries={"openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync")}
    )
    prod_map = MirrorMap(
        entries={"openJiuwen-ai/prod": MirrorTarget("openJiuwen", "prod")}
    )
    reloaded = StateStore(path)
    assert {
        p.pending_id for p in reloaded.list_open_pendings(local_only=True, mirror_map=studio_map)
    } == {"studio-1"}
    assert {
        p.pending_id for p in reloaded.list_open_pendings(local_only=True, mirror_map=prod_map)
    } == {"prod-1"}


def test_peer_pending_not_overwritten_on_save(tmp_path: Path) -> None:
    path = tmp_path / "shared.json"
    prod = StateStore(path, reload_on_save=True)
    studio = StateStore(path, reload_on_save=True)
    studio.add_pending_webhook(
        PendingWebhook(
            pending_id="studio-1",
            source="gitcode",
            lane_key="issue_pair:b#1",
            delivery_id="d-studio",
            attempts=1,
            payload={"project": {"path_with_namespace": "openJiuwen/test-sync"}},
        )
    )
    studio.save()
    _ = prod.list_open_pendings(local_only=False)
    studio.bump_pending_attempt("studio-1")
    studio.requeue_pending("studio-1", delay_seconds=30)
    studio.save()
    prod.add_pending_webhook(
        PendingWebhook(
            pending_id="prod-1",
            source="gitcode",
            lane_key="issue_pair:a#1",
            delivery_id="d-prod",
            payload={"project": {"path_with_namespace": "openJiuwen/prod"}},
        )
    )
    prod.save()
    reloaded = StateStore(path)
    item = reloaded.get_pending_webhook("studio-1")
    assert item is not None
    assert item.attempts == 2
    assert item.next_retry_at


def test_pending_is_full_counts_only_local_mirror(tmp_path: Path) -> None:
    path = tmp_path / "shared.json"
    store = StateStore(path, pending_webhook_max=1)
    studio_map = MirrorMap(
        entries={"openJiuwen-ai/test-sync": MirrorTarget("openJiuwen", "test-sync")}
    )
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="peer-1",
            source="gitcode",
            lane_key="issue_pair:openJiuwen/prod#1",
            payload={"project": {"path_with_namespace": "openJiuwen/prod"}},
        )
    )
    # Peer backlog must not exhaust this instance's budget.
    assert store.pending_is_full(mirror_map=studio_map) is False
    store.add_pending_webhook(
        PendingWebhook(
            pending_id="local-1",
            source="gitcode",
            lane_key="issue_pair:openJiuwen/test-sync#1",
            payload={"project": {"path_with_namespace": "openJiuwen/test-sync"}},
        )
    )
    assert store.pending_is_full(mirror_map=studio_map) is True
