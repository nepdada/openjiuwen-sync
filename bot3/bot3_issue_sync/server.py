"""HTTP entrypoint for GitCode / GitHub issue webhooks."""

from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from .logutil import log

from .events import parse_gitcode_webhook
from .github_events import parse_github_webhook
from .issue_queue import IssueSyncQueue
from .lane_keys import resolve_gitcode_lane_key, resolve_github_lane_key
from .pending_owner import (
    gitcode_repo_in_mirror,
    github_repo_in_mirror,
)
from .gitcode_client import is_gitcode_rate_limited
from .pending_retry import (
    deferred_retry_delay_seconds,
    rate_limit_wait_exhausted,
    should_schedule_retry_wake,
)
from .state import PendingWebhook, StateStore
from .webhook import verify_github_signature, verify_gitcode_webhook_secret

_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024

_inflight_lock = threading.Lock()
_inflight_deliveries: set[str] = set()


def _claim_delivery(delivery_id: str) -> bool:
    if not delivery_id:
        return True
    with _inflight_lock:
        if delivery_id in _inflight_deliveries:
            return False
        _inflight_deliveries.add(delivery_id)
        return True


def _release_delivery(delivery_id: str) -> None:
    if not delivery_id:
        return
    with _inflight_lock:
        _inflight_deliveries.discard(delivery_id)


def _path_kind(path: str) -> str | None:
    normalized = urlparse(path).path.rstrip("/") or "/"
    if (
        normalized in {"/healthz", "/health"}
        or normalized.endswith("/healthz")
        or normalized.endswith("/health")
    ):
        return "health"
    if normalized.endswith("/gitcode/webhook"):
        return "gitcode"
    if normalized.endswith("/github/webhook"):
        return "github"
    return None


def start_server(
    config: Any,
    store: StateStore,
    processor: Any,
    reverse_processor: Any | None = None,
    *,
    queue: IssueSyncQueue | None = None,
) -> ThreadingHTTPServer:
    """Create the Bot3 HTTP server; callers own its serve/shutdown lifecycle."""

    schedule_lock = threading.Lock()
    inflight_lock = threading.Lock()
    # pending_ids currently submitted to the in-memory queue (this process).
    inflight_scheduled: set[str] = set()

    def _schedule_pending(pending: PendingWebhook) -> bool:
        """Try to put a durable pending onto the in-memory queue."""

        pending_id = pending.pending_id

        def _run() -> None:
            try:
                _execute_pending(pending_id)
            finally:
                with inflight_lock:
                    inflight_scheduled.discard(pending_id)

        with inflight_lock:
            inflight_scheduled.add(pending_id)
        if not issue_queue.try_submit(pending.lane_key, _run):
            with inflight_lock:
                inflight_scheduled.discard(pending_id)
            return False
        store.mark_pending_scheduled(pending_id)
        store.save_if_dirty()
        return True

    def _wake_drain_after(delay_seconds: float) -> None:
        delay = max(0.05, float(delay_seconds))

        def _wake() -> None:
            try:
                _drain_pendings()
            except Exception:  # noqa: BLE001 - timer must not crash process
                log("bot3", f"deferred retry wake failed\n{traceback.format_exc()}")

        threading.Timer(delay, _wake).start()

    def _retry_delay_remaining(pending: PendingWebhook) -> float | None:
        raw = (pending.next_retry_at or "").strip()
        if not raw:
            return None
        try:
            retry_at = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        remaining = (retry_at - datetime.now(timezone.utc)).total_seconds()
        return max(0.05, remaining)

    def _requeue_with_backoff(pending_id: str, *, reason: str) -> None:
        pending = store.get_pending_webhook(pending_id)
        # Quota waits are provider throttling, not failing work: they must not
        # burn the abandon budget or inflate the backoff for real failures.
        attempts = (
            max(1, int(pending.attempts) - int(pending.rate_limited_attempts))
            if pending is not None
            else 1
        )
        max_attempts = max(
            1, int(getattr(config, "deferred_retry_max_attempts", 20) or 20)
        )
        if attempts >= max_attempts:
            store.mark_pending_done(pending_id)
            store.save_if_dirty()
            log(
                "bot3",
                f"webhook abandoned pending={pending_id} reason={reason} "
                f"attempts={attempts} max_attempts={max_attempts}",
            )
            return
        base = float(getattr(config, "deferred_retry_base_seconds", 1.0) or 1.0)
        cap = float(getattr(config, "deferred_retry_max_seconds", 60.0) or 60.0)
        delay = deferred_retry_delay_seconds(
            attempts, base_seconds=base, max_seconds=cap
        )
        store.requeue_pending(pending_id, delay_seconds=delay)
        store.save_if_dirty()
        log(
            "bot3",
            f"webhook requeue pending={pending_id} reason={reason} "
            f"attempts={attempts} delay_s={delay:.2f}",
        )

    def _requeue_rate_limited(pending_id: str) -> None:
        pending = store.get_pending_webhook(pending_id)
        max_wait = float(getattr(config, "rate_limit_max_wait_seconds", 0.0) or 0.0)
        if pending is not None and rate_limit_wait_exhausted(
            pending.created_at, max_wait_seconds=max_wait
        ):
            store.mark_pending_done(pending_id)
            store.save_if_dirty()
            log(
                "bot3",
                f"webhook abandoned pending={pending_id} reason=rate_limit_timeout "
                f"created_at={pending.created_at or '-'} max_wait_s={max_wait:.0f}",
            )
            return
        store.mark_pending_rate_limited(pending_id)
        delay = max(
            1.0,
            float(getattr(config, "rate_limit_retry_seconds", 3600.0) or 3600.0),
        )
        store.requeue_pending(pending_id, delay_seconds=delay)
        store.save_if_dirty()
        pending = store.get_pending_webhook(pending_id)
        attempts = int(pending.attempts) if pending is not None else 0
        quota_attempts = int(pending.rate_limited_attempts) if pending is not None else 0
        log(
            "bot3",
            f"webhook requeue pending={pending_id} reason=rate_limit "
            f"attempts={attempts} rate_limited={quota_attempts} delay_s={delay:.2f}",
        )

    def _maybe_prune_comments(*, force: bool = False) -> None:
        retention = int(getattr(config, "comment_prune_retention_days", 90) or 0)
        if retention <= 0:
            return
        interval = float(
            getattr(config, "comment_prune_interval_seconds", 3600.0) or 3600.0
        )
        try:
            stats = store.maybe_prune_stale_comments(
                retention_days=retention,
                min_interval_seconds=interval,
                force=force,
            )
        except Exception:  # noqa: BLE001 - prune must not break webhook path
            log(
                "bot3",
                f"comment prune failed\n{traceback.format_exc()}",
            )
            return
        if stats.pruned_comments or stats.compacted_issues:
            store.save_if_dirty()
            log(
                "bot3",
                "closed-issue retention "
                f"pruned_comments={stats.pruned_comments} "
                f"compacted_issues={stats.compacted_issues} "
                f"closed_issues_scanned={stats.scanned_closed_issues} "
                f"retention_days={retention}",
            )

    def _drain_pendings(*, recover_scheduled: bool = False) -> None:
        waiting_delay: float | None = None
        with schedule_lock:
            can_schedule = True
            with inflight_lock:
                inflight_ids = set(inflight_scheduled)
            for pending in store.list_open_pendings(
                local_only=True, mirror_map=getattr(config, "mirror_map", None)
            ):
                if pending.status == "scheduled":
                    if recover_scheduled or pending.pending_id not in inflight_ids:
                        # Restart / orphan: durable claim without a live queue slot.
                        pending.status = "pending"
                        store.mark_dirty()
                    else:
                        # Live worker owns it; do not re-queue.
                        continue
                if not store.pending_is_ready(pending):
                    remaining = _retry_delay_remaining(pending)
                    if remaining is not None:
                        waiting_delay = (
                            remaining
                            if waiting_delay is None
                            else min(waiting_delay, remaining)
                        )
                    continue
                if not can_schedule or not issue_queue.has_capacity():
                    can_schedule = False
                    continue
                if pending.delivery_id and store.seen_delivery(pending.delivery_id):
                    store.mark_pending_done(pending.pending_id)
                    continue
                if pending.delivery_id and not _claim_delivery(pending.delivery_id):
                    continue
                if not _schedule_pending(pending):
                    if pending.delivery_id:
                        _release_delivery(pending.delivery_id)
                    can_schedule = False
                    continue
            store.save_if_dirty()
        if waiting_delay is not None:
            interval = float(
                getattr(config, "pending_drain_interval_seconds", 10.0) or 0.0
            )
            if should_schedule_retry_wake(
                waiting_delay, drain_interval_seconds=interval
            ):
                _wake_drain_after(waiting_delay)

    def _execute_pending(pending_id: str) -> None:
        pending = store.get_pending_webhook(pending_id)
        if pending is None:
            return
        if not store.owns_pending(
            pending, mirror_map=getattr(config, "mirror_map", None)
        ):
            # Wrong instance scheduled this (legacy / race): put back so the
            # owning instance can drain it; do not leave status=scheduled.
            store.requeue_pending(pending_id, delay_seconds=0)
            store.save_if_dirty()
            log(
                "bot3",
                f"webhook requeue foreign pending={pending_id} "
                f"source={pending.source!r} lane={pending.lane_key!r}",
                verbose=True,
            )
            return
        delivery_id = pending.delivery_id
        started = time.monotonic()
        action = "skipped"
        try:
            if delivery_id and store.seen_delivery(delivery_id):
                action = "duplicate"
                store.mark_pending_done(pending_id)
                store.save_if_dirty()
                return
            store.bump_pending_attempt(pending_id)
            if pending.source == "gitcode":
                if not getattr(config, "enable_gitcode_to_github_sync", False):
                    action = "gitcode_to_github_sync_disabled"
                else:
                    event = parse_gitcode_webhook(
                        pending.payload, headers=dict(pending.headers)
                    )
                    if event is None:
                        action = "skipped"
                    else:
                        action = processor.process(event)
            elif pending.source == "github":
                if reverse_processor is None:
                    action = "reverse_disabled"
                else:
                    event_name = str(pending.headers.get("X-GitHub-Event") or "")
                    event = parse_github_webhook(
                        event_name,
                        pending.payload,
                        headers=dict(pending.headers),
                    )
                    if event is None:
                        action = "skipped"
                    else:
                        action = reverse_processor.process(event)
            else:
                action = "skipped"
            # Terminal handled results clear pending; failures / deferred keep it.
            if action in {"deferred", "error"}:
                _requeue_with_backoff(pending_id, reason=action)
            else:
                store.mark_pending_done(pending_id)
                store.save_if_dirty()
            log(
                "bot3",
                f"webhook done pending={pending_id} delivery={delivery_id or '-'} "
                f"action={action} elapsed_ms={int((time.monotonic() - started) * 1000)} "
                f"lane={pending.lane_key}",
                verbose=action == "skipped",
            )
            _maybe_prune_comments()
        except Exception as exc:
            # Keep durable pending for retry / restart drain (attempt already bumped).
            if is_gitcode_rate_limited(exc):
                # Expected and self-healing: one line per event, because a
                # quota window can cover thousands of them.
                log(
                    "bot3",
                    f"webhook rate limited pending={pending_id} "
                    f"delivery={delivery_id or '-'}: {exc}",
                )
                _requeue_rate_limited(pending_id)
            else:
                log(
                    "bot3",
                    f"webhook worker failed pending={pending_id} "
                    f"delivery={delivery_id or '-'}\n{traceback.format_exc()}",
                )
                _requeue_with_backoff(pending_id, reason="exception")
        finally:
            _release_delivery(delivery_id)
            _drain_pendings()

    issue_queue = queue or IssueSyncQueue(
        max_concurrent=int(getattr(config, "webhook_max_concurrent", 10) or 10),
        queue_max_size=int(getattr(config, "webhook_queue_max_size", 100) or 100),
        on_capacity_freed=_drain_pendings,
    )

    # Restart recovery: re-queue durable pendings owned by this instance.
    _drain_pendings(recover_scheduled=True)
    _maybe_prune_comments(force=True)

    drain_interval = float(
        getattr(config, "pending_drain_interval_seconds", 10.0) or 10.0
    )
    if drain_interval > 0:

        def _periodic_drain() -> None:
            while True:
                time.sleep(drain_interval)
                try:
                    _drain_pendings()
                except Exception:  # noqa: BLE001 - background loop must continue
                    log(
                        "bot3",
                        f"periodic pending drain failed\n{traceback.format_exc()}",
                    )

        threading.Thread(
            target=_periodic_drain,
            name="bot3-pending-drain",
            daemon=True,
        ).start()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if _path_kind(self.path) == "health":
                mirror = getattr(config, "mirror_map", None)
                with inflight_lock:
                    inflight_n = len(inflight_scheduled)
                self._write_json(
                    {
                        "ok": True,
                        "service": "bot3-issue-sync",
                        "webhook_max_concurrent": issue_queue.max_concurrent,
                        "webhook_queue_max_size": issue_queue.queue_max_size,
                        "queue_depth": issue_queue.queued_count(),
                        "pending_webhooks": store.pending_count(),
                        "local_pending_webhooks": store.pending_count(
                            local_only=True, mirror_map=mirror
                        ),
                        "inflight_scheduled": inflight_n,
                    }
                )
                return
            self._write_json({"ok": False, "action": "not_found"}, status=404)

        def do_POST(self) -> None:
            kind = _path_kind(self.path)
            if kind not in {"gitcode", "github"}:
                self._write_json({"ok": False, "action": "not_found"}, status=404)
                return

            body = self._read_body()
            if body is None:
                return
            if kind == "gitcode" and not getattr(
                config, "enable_gitcode_to_github_sync", False
            ):
                self._write_json(
                    {
                        "ok": True,
                        "source": "gitcode",
                        "action": "skipped",
                        "reason": "gitcode_to_github_sync_disabled",
                    }
                )
                return
            if kind == "github":
                signature = self.headers.get("X-Hub-Signature-256", "")
                if not verify_github_signature(
                    body,
                    signature_header=signature,
                    secret=getattr(config, "github_webhook_secret", ""),
                ):
                    self._write_json({"ok": False, "action": "unauthorized"}, status=401)
                    return
                self._accept_github_webhook(body)
                return

            token = self.headers.get("X-GitCode-Token") or self.headers.get(
                "X-Gitlab-Token", ""
            )
            if not verify_gitcode_webhook_secret(
                header_token=token, secret=config.webhook_secret
            ):
                self._write_json({"ok": False, "action": "unauthorized"}, status=401)
                return
            self._accept_gitcode_webhook(body)

        def _accept_gitcode_webhook(self, body: bytes) -> None:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if not isinstance(payload, dict):
                self._write_json({"ok": False, "action": "skipped"})
                return

            headers = dict(self.headers.items())
            event = parse_gitcode_webhook(payload, headers=headers)
            if event is None:
                kind = str(payload.get("object_kind") or payload.get("event_type") or "")
                attrs = payload.get("object_attributes")
                nested_action = ""
                noteable = ""
                if isinstance(attrs, dict):
                    nested_action = str(attrs.get("action") or "")
                    noteable = str(attrs.get("noteable_type") or "")
                top_action = str(payload.get("action") or "")
                if kind.lower() == "note" and (
                    noteable.lower() in {"mergerequest", "merge_request", "commit"}
                    or ("merge_request" in payload and "issue" not in payload)
                ):
                    log(
                        "bot3",
                        "action=skipped non-issue note "
                        f"noteable_type={noteable!r} action={top_action or nested_action!r}",
                        verbose=True,
                    )
                else:
                    log(
                        "bot3",
                        "action=skipped webhook malformed or unsupported "
                        f"object_kind={kind!r} action={top_action or nested_action!r} "
                        f"noteable_type={noteable!r} keys={sorted(payload.keys())}",
                    )
                self._write_json({"ok": False, "action": "skipped"})
                return

            mirror_map = getattr(config, "mirror_map", None)
            if mirror_map is not None and not gitcode_repo_in_mirror(
                event.gitcode_repo, mirror_map
            ):
                log(
                    "bot3",
                    f"action=skipped unmapped GitCode repository "
                    f"gitcode_repo={event.gitcode_repo}",
                    verbose=True,
                )
                self._write_json(
                    {
                        "ok": True,
                        "action": "skipped",
                        "reason": "unmapped",
                        "gitcode_repo": event.gitcode_repo,
                    },
                    status=202,
                )
                return

            delivery_id = event.delivery_id or ""
            if delivery_id and store.seen_delivery(delivery_id):
                self._write_json(
                    {
                        "ok": True,
                        "action": "duplicate_processed",
                        "delivery_id": delivery_id,
                    },
                    status=202,
                )
                return

            if store.pending_is_full(mirror_map=getattr(config, "mirror_map", None)):
                log("bot3", "webhook rejected pending store full")
                self._write_json(
                    {"ok": False, "action": "pending_full"},
                    status=503,
                )
                return

            if delivery_id and not _claim_delivery(delivery_id):
                self._write_json(
                    {
                        "ok": True,
                        "action": "already_inflight",
                        "delivery_id": delivery_id,
                    },
                    status=202,
                )
                return

            lane_key = resolve_gitcode_lane_key(store, event)
            pending = PendingWebhook(
                pending_id=str(uuid.uuid4()),
                source="gitcode",
                lane_key=lane_key,
                delivery_id=delivery_id,
                payload=payload,
                headers={str(k): str(v) for k, v in headers.items()},
            )
            try:
                store.add_pending_webhook(pending)
                store.save()
            except Exception as exc:  # noqa: BLE001
                _release_delivery(delivery_id)
                log("bot3", f"pending durable save failed error={exc}")
                self._write_json({"ok": False, "action": "pending_save_failed"}, status=503)
                return

            scheduled = _schedule_pending(pending)
            if not scheduled:
                # Do not hold the delivery claim across durable-only wait; drain
                # must be able to claim later when capacity frees.
                _release_delivery(delivery_id)
                log(
                    "bot3",
                    f"webhook accepted durable-only pending={pending.pending_id} "
                    f"lane={lane_key} queue_depth={issue_queue.queued_count()}",
                    verbose=True,
                )
            self._write_json(
                {
                    "ok": True,
                    "action": "accepted",
                    "delivery_id": delivery_id,
                    "pending_id": pending.pending_id,
                    "lane_key": lane_key,
                    "scheduled": scheduled,
                },
                status=202,
            )

        def _accept_github_webhook(self, body: bytes) -> None:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            if not isinstance(payload, dict):
                self._write_json({"ok": False, "action": "skipped"})
                return
            headers = dict(self.headers.items())
            event_name = self.headers.get("X-GitHub-Event", "")
            event = parse_github_webhook(event_name, payload, headers=headers)
            if event is None:
                self._write_json({"ok": False, "action": "skipped"})
                return
            if reverse_processor is None:
                log("bot3", "action=reverse_disabled GitHub webhook received")
                self._write_json({"ok": False, "action": "reverse_disabled"})
                return

            mirror_map = getattr(config, "mirror_map", None)
            if mirror_map is not None and not github_repo_in_mirror(
                event.github_repo, mirror_map
            ):
                log(
                    "bot3",
                    f"action=skipped unmapped GitHub repository "
                    f"github_repo={event.github_repo}",
                    verbose=True,
                )
                self._write_json(
                    {
                        "ok": True,
                        "action": "skipped",
                        "reason": "unmapped",
                        "github_repo": event.github_repo,
                    },
                    status=202,
                )
                return

            delivery_id = event.delivery_id or ""
            if delivery_id and store.seen_delivery(delivery_id):
                self._write_json(
                    {
                        "ok": True,
                        "action": "duplicate_processed",
                        "delivery_id": delivery_id,
                    },
                    status=202,
                )
                return

            if store.pending_is_full(mirror_map=getattr(config, "mirror_map", None)):
                self._write_json({"ok": False, "action": "pending_full"}, status=503)
                return

            if delivery_id and not _claim_delivery(delivery_id):
                self._write_json(
                    {
                        "ok": True,
                        "action": "already_inflight",
                        "delivery_id": delivery_id,
                    },
                    status=202,
                )
                return

            lane_key = resolve_github_lane_key(store, event)
            pending = PendingWebhook(
                pending_id=str(uuid.uuid4()),
                source="github",
                lane_key=lane_key,
                delivery_id=delivery_id,
                payload=payload,
                headers={str(k): str(v) for k, v in headers.items()},
            )
            try:
                store.add_pending_webhook(pending)
                store.save()
            except Exception as exc:  # noqa: BLE001
                _release_delivery(delivery_id)
                log("bot3", f"pending durable save failed error={exc}")
                self._write_json({"ok": False, "action": "pending_save_failed"}, status=503)
                return

            scheduled = _schedule_pending(pending)
            if not scheduled:
                _release_delivery(delivery_id)
                log(
                    "bot3",
                    f"webhook accepted durable-only pending={pending.pending_id} "
                    f"lane={lane_key} queue_depth={issue_queue.queued_count()}",
                    verbose=True,
                )
            self._write_json(
                {
                    "ok": True,
                    "action": "accepted",
                    "delivery_id": delivery_id,
                    "pending_id": pending.pending_id,
                    "lane_key": lane_key,
                    "scheduled": scheduled,
                },
                status=202,
            )

        def _read_body(self) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_WEBHOOK_BODY_BYTES:
                self._write_json(
                    {"ok": False, "action": "skipped"}, status=413
                )
                return None
            return self.rfile.read(length)

        def _write_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
            try:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if status == 503:
                    self.send_header("Retry-After", "30")
                self.end_headers()
                self.wfile.write(raw)
            except _CLIENT_DISCONNECT_ERRORS:
                return

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer((config.host, config.port), Handler)
    log(
        "bot3",
        f"webhook server listening on {config.host}:{server.server_port} "
        f"(max_concurrent={issue_queue.max_concurrent} "
        f"queue_max={issue_queue.queue_max_size})",
    )
    return server
