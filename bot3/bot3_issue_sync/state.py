"""JSON-backed issue/comment mapping state for Bot3."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Optional, TypeVar

from .logutil import log

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap

MAX_PROCESSED_DELIVERIES = 2000
DEFAULT_PENDING_WEBHOOK_MAX = 5000

T = TypeVar("T")

_STATE_STORE_GUARD = threading.Lock()
_STATE_STORES: dict[str, "StateStore"] = {}


class StateCorruptedError(Exception):
    """Raised when the state file exists but cannot be parsed."""


@dataclass
class PendingWebhook:
    """Durable webhook acceptance record (Phase 1)."""

    pending_id: str
    source: str  # gitcode | github
    lane_key: str
    delivery_id: str = ""
    payload: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    created_at: str = ""
    attempts: int = 0
    # Subset of ``attempts`` spent on GitCode quota errors. Kept monotonic (never
    # decremented) so the shared-PVC merge, which prefers the higher ``attempts``
    # row, cannot silently undo it and discard the long retry window.
    rate_limited_attempts: int = 0
    # pending = accepted not done; scheduled = in memory queue; done = finished
    status: str = "pending"
    # ISO-8601 UTC; empty means eligible immediately.
    next_retry_at: str = ""


@dataclass
class IssueMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    github_repo: str
    github_issue_number: int
    gitcode_issue_id: str = ""
    github_issue_node_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    last_synced_gitcode_updated_at: str = ""
    body_hash: str = ""
    # Per-platform hashes of the last known *user* body on each side (after
    # normalize, with destination-side link rewrite when we wrote that side).
    # Echo suppression matches inbound against the hash for that side so a
    # later write to the opposite side cannot re-mirror a stale webhook.
    github_body_hash: str = ""
    gitcode_body_hash: str = ""
    title_hash: str = ""
    last_write_source: str = ""
    last_write_at: str = ""
    # Fingerprint of labels/priority/type last written by reverse sync; used to
    # suppress GitCode→GitHub field echoes of our own reverse writes.
    field_hash: str = ""
    field_write_at: str = ""
    # Ordinary GitHub names POSTed at reverse create. Same-name ``labeled``
    # hooks within 60s of ``created_at`` are skipped so GitHub's create-time
    # burst does not pay a second GitCode write.
    reverse_seed_labels: tuple[str, ...] = ()
    # Sticky: set from webhook when issue becomes security/confidential; cleared
    # when webhook shows a non-security type or explicit non-hole. While True,
    # content/comment sync is halted (type + close/reopen still sync).
    security_sync_halted: bool = False
    # ISO-8601 UTC when the mirrored issue was last closed; empty while open.
    # Used only to age out comment mappings (issue rows are kept).
    closed_at: str = ""


@dataclass
class CommentPruneStats:
    pruned_comments: int = 0
    scanned_closed_issues: int = 0
    compacted_issues: int = 0

    @property
    def any_changed(self) -> bool:
        return self.pruned_comments > 0 or self.compacted_issues > 0


def _issue_has_compactable_fields(mapping: IssueMapping) -> bool:
    return bool(
        mapping.body_hash
        or mapping.github_body_hash
        or mapping.gitcode_body_hash
        or mapping.title_hash
        or mapping.field_hash
        or mapping.field_write_at
        or mapping.reverse_seed_labels
        or mapping.last_write_source
        or mapping.last_write_at
        or mapping.last_synced_gitcode_updated_at
    )


def _compact_closed_issue_fields(mapping: IssueMapping) -> bool:
    """Clear echo-suppression / sync meta; keep identity + security + closed_at."""
    if not _issue_has_compactable_fields(mapping):
        return False
    mapping.body_hash = ""
    mapping.github_body_hash = ""
    mapping.gitcode_body_hash = ""
    mapping.title_hash = ""
    mapping.field_hash = ""
    mapping.field_write_at = ""
    mapping.reverse_seed_labels = ()
    mapping.last_write_source = ""
    mapping.last_write_at = ""
    mapping.last_synced_gitcode_updated_at = ""
    mapping.updated_at = _utc_now()
    return True


@dataclass
class CommentMapping:
    gitcode_repo: str
    gitcode_issue_number: int
    gitcode_comment_id: str
    github_repo: str
    github_issue_number: int
    github_comment_id: int
    created_at: str = ""
    updated_at: str = ""
    last_synced_gitcode_updated_at: str = ""
    body_hash: str = ""
    github_body_hash: str = ""
    gitcode_body_hash: str = ""
    last_write_source: str = ""
    last_write_at: str = ""


@dataclass
class _Bot3State:
    issues: dict[str, IssueMapping] = field(default_factory=dict)
    issue_id_index: dict[str, str] = field(default_factory=dict)
    github_issue_index: dict[str, str] = field(default_factory=dict)
    comments: dict[str, CommentMapping] = field(default_factory=dict)
    github_comment_index: dict[str, str] = field(default_factory=dict)
    processed_deliveries: list[str] = field(default_factory=list)
    pending_webhooks: dict[str, PendingWebhook] = field(default_factory=dict)
    # GitHub issue keys whose reverse create POST may already have written.
    # Survives OOM so a retry can list-and-adopt instead of opening another
    # GitCode issue (agent-core#809).
    reverse_create_inflight: dict[str, str] = field(default_factory=dict)


def issue_key(gitcode_repo: str, number: int) -> str:
    return f"{gitcode_repo}#{number}"


def comment_key(gitcode_repo: str, issue_number: int, comment_id: str) -> str:
    return f"{gitcode_repo}#{issue_number}#{comment_id}"


def _issue_id_index_key(gitcode_repo: str, issue_id: str) -> str:
    return f"{gitcode_repo}#{issue_id}"


def github_issue_index_key(github_repo: str, github_issue_number: int) -> str:
    return f"{github_repo}#{github_issue_number}"


def _parse_inflight_map(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        text = str(key or "").strip()
        if not text:
            continue
        out[text] = str(value or "")
    return out


def github_comment_index_key(github_repo: str, github_comment_id: int) -> str:
    return f"{github_repo}#{github_comment_id}"


def _rebuild_indexes(state: _Bot3State) -> None:
    state.issue_id_index = {}
    state.github_issue_index = {}
    state.github_comment_index = {}
    for key, mapping in state.issues.items():
        if mapping.gitcode_issue_id:
            state.issue_id_index[
                _issue_id_index_key(mapping.gitcode_repo, mapping.gitcode_issue_id)
            ] = key
        if mapping.github_repo and mapping.github_issue_number:
            gh_key = github_issue_index_key(
                mapping.github_repo, mapping.github_issue_number
            )
            state.github_issue_index[gh_key] = key
    for key, mapping in state.comments.items():
        if mapping.github_repo and mapping.github_comment_id:
            gh_key = github_comment_index_key(
                mapping.github_repo, mapping.github_comment_id
            )
            state.github_comment_index[gh_key] = key


def _rebuild_github_indexes(state: _Bot3State) -> None:
    """Backward-compatible alias used by older tests/callers."""
    _rebuild_indexes(state)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_utc(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _prefer_newer(disk_item: T, memory_item: T) -> T:
    disk_updated = str(getattr(disk_item, "updated_at", "") or "")
    memory_updated = str(getattr(memory_item, "updated_at", "") or "")
    return memory_item if memory_updated >= disk_updated else disk_item


def _merge_comments(
    disk: dict[str, CommentMapping],
    memory: dict[str, CommentMapping],
    *,
    deleted_comments: set[str],
    locally_added_comments: set[str] | None = None,
) -> dict[str, CommentMapping]:
    """Merge comments without resurrecting rows a peer already deleted.

    Memory-only keys are kept solely when this process created/updated them
    (``locally_added_comments``). Stale copies loaded from an older shared-PVC
    snapshot must not rewrite a peer's ``delete_comment`` / prune.
    """
    local_adds = locally_added_comments or set()
    out = dict(disk)
    for key, mapping in memory.items():
        existing = out.get(key)
        if existing is None:
            if key in local_adds:
                out[key] = mapping
            continue
        out[key] = _prefer_newer(existing, mapping)
    for key in deleted_comments:
        out.pop(key, None)
    return out


def _merge_states(
    disk: _Bot3State,
    memory: _Bot3State,
    *,
    deleted_comments: set[str],
    deleted_pendings: set[str] | None = None,
    locally_added_pendings: set[str] | None = None,
    locally_added_comments: set[str] | None = None,
    deleted_issues: set[str] | None = None,
    deleted_inflight: set[str] | None = None,
) -> _Bot3State:
    """Union disk + in-memory mutations for cross-process save safety."""
    issues = dict(disk.issues)
    for key, mapping in memory.issues.items():
        existing = issues.get(key)
        issues[key] = mapping if existing is None else _prefer_newer(existing, mapping)
    for key in deleted_issues or ():
        issues.pop(key, None)

    comments = _merge_comments(
        disk.comments,
        memory.comments,
        deleted_comments=deleted_comments,
        locally_added_comments=locally_added_comments,
    )

    seen: set[str] = set()
    deliveries: list[str] = []
    for delivery_id in list(memory.processed_deliveries) + list(disk.processed_deliveries):
        if not delivery_id or delivery_id in seen:
            continue
        seen.add(delivery_id)
        deliveries.append(delivery_id)
    overflow = len(deliveries) - MAX_PROCESSED_DELIVERIES
    if overflow > 0:
        del deliveries[:overflow]

    inflight = dict(disk.reverse_create_inflight)
    inflight.update(memory.reverse_create_inflight)
    for key in deleted_inflight or ():
        inflight.pop(key, None)

    merged = _Bot3State(
        issues=issues,
        comments=comments,
        processed_deliveries=deliveries,
        pending_webhooks=_merge_pending(
            disk.pending_webhooks,
            memory.pending_webhooks,
            deleted_pendings=deleted_pendings or set(),
            locally_added_pendings=locally_added_pendings or set(),
        ),
        reverse_create_inflight=inflight,
    )
    _rebuild_indexes(merged)
    return merged


def _pending_retry_at(item: PendingWebhook) -> str:
    return str(item.next_retry_at or "")


def _prefer_pending(disk_item: PendingWebhook, memory_item: PendingWebhook) -> PendingWebhook:
    """Pick the fresher pending row when both sides have the same id."""
    if memory_item.attempts != disk_item.attempts:
        return (
            memory_item
            if memory_item.attempts > disk_item.attempts
            else disk_item
        )
    # "scheduled" is an in-process claim; keep local claim over disk pending.
    if memory_item.status == "scheduled" and disk_item.status != "scheduled":
        return memory_item
    if disk_item.status == "scheduled" and memory_item.status != "scheduled":
        return disk_item
    # Later backoff window usually means a newer requeue.
    if _pending_retry_at(memory_item) >= _pending_retry_at(disk_item):
        return memory_item
    return disk_item


def _merge_pending(
    disk: dict[str, PendingWebhook],
    memory: dict[str, PendingWebhook],
    *,
    deleted_pendings: set[str],
    locally_added_pendings: set[str] | None = None,
) -> dict[str, PendingWebhook]:
    """Merge pendings without resurrecting rows a peer already deleted.

    Memory-only ids are kept solely when this process created them
    (``locally_added_pendings``). Stale copies loaded from an older disk
    snapshot must not rewrite a peer's ``mark_pending_done``.
    """
    local_adds = locally_added_pendings or set()
    out = dict(disk)
    for key, item in memory.items():
        existing = out.get(key)
        if existing is None:
            if key in local_adds:
                out[key] = item
            continue
        out[key] = _prefer_pending(existing, item)
    for key in deleted_pendings:
        out.pop(key, None)
    return {k: v for k, v in out.items() if v.status != "done"}


def _pending_asdict_for_disk(item: PendingWebhook) -> dict:
    """Serialize pending; never persist ephemeral ``scheduled`` claims."""
    payload = asdict(item)
    if payload.get("status") == "scheduled":
        payload["status"] = "pending"
        payload["next_retry_at"] = ""
    return payload


class StateStore:
    def __init__(
        self,
        path: Path,
        *,
        reload_on_save: bool = True,
        pretty_json: bool = False,
        pending_webhook_max: int = DEFAULT_PENDING_WEBHOOK_MAX,
        mirror_map: "MirrorMap | None" = None,
    ) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._lock_path = path.with_suffix(path.suffix + ".lock")
        self._deleted_comments: set[str] = set()
        self._deleted_pendings: set[str] = set()
        self._deleted_issues: set[str] = set()
        self._deleted_inflight: set[str] = set()
        # Pendings/comments created by this process and not yet known to be on
        # disk. Prevents merge-on-save from resurrecting peer-deleted rows that
        # still linger in memory from an older shared-PVC snapshot.
        self._locally_added_pendings: set[str] = set()
        self._locally_added_comments: set[str] = set()
        self._reload_on_save = bool(reload_on_save)
        self._pretty_json = bool(pretty_json)
        self._pending_webhook_max = max(1, int(pending_webhook_max))
        self._mirror_map = mirror_map
        self._dirty = False
        self._loaded_mtime: float | None = None
        self._last_comment_prune_mono: float = 0.0
        self._state = self._load_unlocked()
        self._refresh_mtime_unlocked()

    def owns_pending(
        self,
        item: PendingWebhook,
        *,
        mirror_map: "MirrorMap | None" = None,
    ) -> bool:
        """True when this process should execute the pending (via mirror map)."""
        from .pending_owner import is_local_pending

        return is_local_pending(item, mirror_map=mirror_map)

    def _refresh_mtime_unlocked(self) -> None:
        try:
            self._loaded_mtime = self._path.stat().st_mtime if self._path.is_file() else None
        except OSError:
            self._loaded_mtime = None

    def _mtime_changed_unlocked(self) -> bool:
        try:
            if not self._path.is_file():
                return self._loaded_mtime is not None
            return self._path.stat().st_mtime != self._loaded_mtime
        except OSError:
            return False

    def _sync_from_disk_if_stale_unlocked(self) -> None:
        """Reload+merge when another process (e.g. studio/prod peer) wrote the file."""
        if not self._mtime_changed_unlocked():
            return
        disk = self._load_unlocked()
        self._state = _merge_states(
            disk,
            self._state,
            deleted_comments=self._deleted_comments,
            deleted_pendings=self._deleted_pendings,
            locally_added_pendings=self._locally_added_pendings,
            locally_added_comments=self._locally_added_comments,
            deleted_issues=self._deleted_issues,
            deleted_inflight=self._deleted_inflight,
        )
        # Anything present on disk no longer needs the local-add carve-out.
        self._locally_added_pendings -= set(disk.pending_webhooks)
        self._locally_added_comments -= set(disk.comments)
        self._refresh_mtime_unlocked()

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Process-wide exclusive lock for read-modify-write of the state file."""
        with self._lock:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> _Bot3State:
        if not self._path.is_file():
            return _Bot3State()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise StateCorruptedError(
                f"Corrupted state file: {self._path}"
            ) from exc
        if not isinstance(raw, dict):
            raise StateCorruptedError(
                f"Corrupted state file: {self._path}"
            )
        issues = {
            key: IssueMapping(
                **{
                    field_name: value[field_name]
                    for field_name in IssueMapping.__dataclass_fields__
                    if field_name in value
                }
            )
            for key, value in (raw.get("issues") or {}).items()
            if isinstance(value, dict)
        }
        comments = {
            key: CommentMapping(
                **{
                    field_name: value[field_name]
                    for field_name in CommentMapping.__dataclass_fields__
                    if field_name in value
                }
            )
            for key, value in (raw.get("comments") or {}).items()
            if isinstance(value, dict)
        }
        issue_id_index = dict(raw.get("issue_id_index") or {})
        github_issue_index = dict(raw.get("github_issue_index") or {})
        processed_deliveries = list(raw.get("processed_deliveries") or [])
        github_comment_index = dict(raw.get("github_comment_index") or {})
        pending_webhooks: dict[str, PendingWebhook] = {}
        for key, value in (raw.get("pending_webhooks") or {}).items():
            if not isinstance(value, dict):
                continue
            try:
                pending_webhooks[str(key)] = PendingWebhook(
                    pending_id=str(value.get("pending_id") or key),
                    source=str(value.get("source") or ""),
                    lane_key=str(value.get("lane_key") or ""),
                    delivery_id=str(value.get("delivery_id") or ""),
                    payload=dict(value.get("payload") or {})
                    if isinstance(value.get("payload"), dict)
                    else {},
                    headers={
                        str(hk): str(hv)
                        for hk, hv in dict(value.get("headers") or {}).items()
                    },
                    created_at=str(value.get("created_at") or ""),
                    attempts=int(value.get("attempts") or 0),
                    rate_limited_attempts=int(
                        value.get("rate_limited_attempts") or 0
                    ),
                    status=str(value.get("status") or "pending"),
                    next_retry_at=str(value.get("next_retry_at") or ""),
                )
            except (TypeError, ValueError):
                continue
        state = _Bot3State(
            issues=issues,
            issue_id_index=issue_id_index,
            github_issue_index=github_issue_index,
            comments=comments,
            github_comment_index=github_comment_index,
            processed_deliveries=processed_deliveries,
            pending_webhooks={
                k: v for k, v in pending_webhooks.items() if v.status != "done"
            },
            reverse_create_inflight=_parse_inflight_map(
                raw.get("reverse_create_inflight")
            ),
        )
        _rebuild_indexes(state)
        return state

    def _write_unlocked(self, state: _Bot3State) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "issues": {
                key: asdict(mapping) for key, mapping in state.issues.items()
            },
            "issue_id_index": dict(state.issue_id_index),
            "github_issue_index": dict(state.github_issue_index),
            "comments": {
                key: asdict(mapping) for key, mapping in state.comments.items()
            },
            "github_comment_index": dict(state.github_comment_index),
            "processed_deliveries": list(state.processed_deliveries),
            "pending_webhooks": {
                key: _pending_asdict_for_disk(item)
                for key, item in state.pending_webhooks.items()
                if item.status != "done"
            },
            "reverse_create_inflight": dict(state.reverse_create_inflight),
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=self._path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                if self._pretty_json:
                    json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
                else:
                    json.dump(payload, tmp_file, separators=(",", ":"), ensure_ascii=False)
            os.replace(tmp_name, self._path)
            self._refresh_mtime_unlocked()
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def save(self) -> None:
        with self._exclusive():
            if self._reload_on_save or self._mtime_changed_unlocked():
                disk = self._load_unlocked()
                self._state = _merge_states(
                    disk,
                    self._state,
                    deleted_comments=self._deleted_comments,
                    deleted_pendings=self._deleted_pendings,
                    locally_added_pendings=self._locally_added_pendings,
                    locally_added_comments=self._locally_added_comments,
                    deleted_issues=self._deleted_issues,
                    deleted_inflight=self._deleted_inflight,
                )
            self._deleted_comments.clear()
            self._deleted_pendings.clear()
            self._deleted_issues.clear()
            self._deleted_inflight.clear()
            self._write_unlocked(self._state)
            # After a successful write, local adds are durable on disk.
            self._locally_added_pendings -= set(self._state.pending_webhooks)
            self._locally_added_comments -= set(self._state.comments)
            self._dirty = False

    def canonicalize_all(self, *, dry_run: bool = False) -> dict[str, object]:
        """Move former-name keys to the current map names. ``dry_run`` does not write."""
        stats: dict[str, object] = {
            "moved": 0,
            "collisions": 0,
            "unchanged": 0,
            "dry_run": dry_run,
        }
        with self._exclusive():
            self._sync_from_disk_if_stale_unlocked()
            seen: set[str] = set()
            for key in list(self._state.issues):
                mapping = self._state.issues.get(key)
                if mapping is None:
                    continue
                number = mapping.gitcode_issue_number
                canonical_gc = self._canonical_gitcode(mapping.gitcode_repo)
                identity = issue_key(canonical_gc, number)
                if identity in seen:
                    continue
                seen.add(identity)
                mm = self._mirror_map
                if mm is None or not mm.involved_gitcode(mapping.gitcode_repo):
                    stats["unchanged"] = int(stats["unchanged"]) + 1
                    continue
                names = self._gitcode_lookup_names(mapping.gitcode_repo)
                present = [
                    issue_key(name, number)
                    for name in names
                    if issue_key(name, number) in self._state.issues
                ]
                canonical_key = issue_key(canonical_gc, number)
                if canonical_key in self._state.issues and any(
                    item != canonical_key for item in present
                ):
                    log(
                        "bot3",
                        f"rename_collision issue {canonical_key} and {present[0]}; "
                        "keeping both",
                    )
                    stats["collisions"] = int(stats["collisions"]) + 1
                    continue
                before = set(self._state.issues)
                self._get_issue_unlocked(mapping.gitcode_repo, number)
                after = set(self._state.issues)
                if before != after:
                    stats["moved"] = int(stats["moved"]) + 1
                else:
                    stats["unchanged"] = int(stats["unchanged"]) + 1
            if dry_run:
                self._state = self._load_unlocked()
                self._dirty = False
                self._deleted_issues.clear()
                self._deleted_comments.clear()
                return stats
            if self._dirty:
                self._deleted_comments.clear()
                self._deleted_pendings.clear()
                self._deleted_issues.clear()
                self._write_unlocked(self._state)
                self._locally_added_pendings -= set(self._state.pending_webhooks)
                self._locally_added_comments -= set(self._state.comments)
                self._dirty = False
        return stats

    @property
    def mirror_map(self) -> "MirrorMap | None":
        return self._mirror_map

    def _canonical_gitcode(self, gitcode_repo: str) -> str:
        mm = self._mirror_map
        if mm is None:
            return gitcode_repo
        return mm.canonicalize_gitcode(gitcode_repo)

    def _canonical_github(self, github_repo: str) -> str:
        mm = self._mirror_map
        if mm is None:
            return github_repo
        return mm.canonicalize_github(github_repo)

    def _gitcode_lookup_names(self, gitcode_repo: str) -> tuple[str, ...]:
        mm = self._mirror_map
        if mm is None or not mm.involved_gitcode(gitcode_repo):
            return (gitcode_repo,)
        return mm.lookup_names_gitcode(gitcode_repo)

    def _github_lookup_names(self, github_repo: str) -> tuple[str, ...]:
        mm = self._mirror_map
        if mm is None or not mm.involved_github(github_repo):
            return (github_repo,)
        return mm.lookup_names_github(github_repo)

    def _migrate_issue_unlocked(
        self, mapping: IssueMapping, found_key: str
    ) -> IssueMapping:
        canonical_gc = self._canonical_gitcode(mapping.gitcode_repo)
        canonical_gh = self._canonical_github(mapping.github_repo)
        number = mapping.gitcode_issue_number
        canonical_key = issue_key(canonical_gc, number)
        if (
            found_key == canonical_key
            and mapping.gitcode_repo == canonical_gc
            and mapping.github_repo == canonical_gh
        ):
            return mapping

        collision = False
        for name in self._gitcode_lookup_names(mapping.gitcode_repo):
            key = issue_key(name, number)
            if key in self._state.issues and key != found_key:
                if key == canonical_key or found_key != canonical_key:
                    collision = True
                    break
        if collision and canonical_key in self._state.issues:
            log(
                "bot3",
                f"rename_collision issue {found_key} and {canonical_key}; "
                "keeping both",
            )
            return self._state.issues[canonical_key]

        mapping.gitcode_repo = canonical_gc
        mapping.github_repo = canonical_gh
        if found_key != canonical_key:
            self._state.issues.pop(found_key, None)
            self._deleted_issues.add(found_key)
            log("bot3", f"renamed issue mapping {found_key} -> {canonical_key}")
        self._state.issues[canonical_key] = mapping

        for name in self._gitcode_lookup_names(canonical_gc):
            old_prefix = f"{name}#{number}#"
            for comment_key_name in list(self._state.comments):
                if not comment_key_name.startswith(old_prefix):
                    continue
                comment = self._state.comments.pop(comment_key_name)
                self._deleted_comments.add(comment_key_name)
                self._locally_added_comments.discard(comment_key_name)
                comment.gitcode_repo = canonical_gc
                comment.github_repo = self._canonical_github(comment.github_repo)
                new_comment_key = comment_key(
                    comment.gitcode_repo,
                    comment.gitcode_issue_number,
                    comment.gitcode_comment_id,
                )
                self._state.comments[new_comment_key] = comment
                self._locally_added_comments.add(new_comment_key)
                self._deleted_comments.discard(new_comment_key)

        _rebuild_indexes(self._state)
        self._dirty = True
        return mapping

    def _get_issue_unlocked(
        self, gitcode_repo: str, number: int
    ) -> Optional[IssueMapping]:
        names = self._gitcode_lookup_names(gitcode_repo)
        canonical = names[0] if names else gitcode_repo
        canonical_key = issue_key(canonical, number)
        if canonical_key in self._state.issues:
            mapping = self._state.issues[canonical_key]
            extra = [
                issue_key(name, number)
                for name in names[1:]
                if issue_key(name, number) in self._state.issues
            ]
            if extra:
                log(
                    "bot3",
                    f"rename_collision issue {canonical_key} and {extra[0]}; "
                    "keeping both",
                )
                return mapping
            return self._migrate_issue_unlocked(mapping, canonical_key)
        for name in names[1:]:
            key = issue_key(name, number)
            mapping = self._state.issues.get(key)
            if mapping is not None:
                return self._migrate_issue_unlocked(mapping, key)
        return None

    def mark_dirty(self) -> None:
        with self._lock:
            self._dirty = True

    def save_if_dirty(self) -> None:
        with self._lock:
            dirty = self._dirty
        if dirty:
            self.save()

    def get_issue(self, gitcode_repo: str, number: int) -> Optional[IssueMapping]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            return self._get_issue_unlocked(gitcode_repo, number)

    def put_issue(self, mapping: IssueMapping, *, allow_rebind: bool = False) -> None:
        """Store a mapping. Refuses to move a GitCode issue to another GitHub issue.

        Forward create and reverse create race on the same GitCode key. A silent
        rebind leaves the original GitHub issue unmapped, which makes reverse
        sync open yet another GitCode mirror (agent-core#809). Meta-driven
        recovery is authoritative and passes ``allow_rebind``.
        """
        with self._lock:
            mapping.gitcode_repo = self._canonical_gitcode(mapping.gitcode_repo)
            mapping.github_repo = self._canonical_github(mapping.github_repo)
            key = issue_key(mapping.gitcode_repo, mapping.gitcode_issue_number)
            if not allow_rebind and self._would_rebind_unlocked(key, mapping):
                return
            now = _utc_now()
            if not mapping.created_at:
                mapping.created_at = now
            mapping.updated_at = now
            for name in self._gitcode_lookup_names(mapping.gitcode_repo):
                old_key = issue_key(name, mapping.gitcode_issue_number)
                if old_key != key and old_key in self._state.issues:
                    self._state.issues.pop(old_key, None)
                    self._deleted_issues.add(old_key)
            self._state.issues[key] = mapping
            if mapping.github_repo and mapping.github_issue_number:
                self._clear_reverse_create_inflight_unlocked(
                    mapping.github_repo, mapping.github_issue_number
                )
            _rebuild_indexes(self._state)
            self._dirty = True

    def _would_rebind_unlocked(self, key: str, mapping: IssueMapping) -> bool:
        existing = self._state.issues.get(key)
        if existing is None:
            return False
        if not existing.github_issue_number or not mapping.github_issue_number:
            return False
        same_issue = (
            existing.github_issue_number == mapping.github_issue_number
            and self._canonical_github(existing.github_repo)
            == self._canonical_github(mapping.github_repo)
        )
        if same_issue:
            return False
        log(
            "bot3",
            f"refusing to rebind {key} from GitHub "
            f"{existing.github_repo}#{existing.github_issue_number} to "
            f"{mapping.github_repo}#{mapping.github_issue_number}",
        )
        return True

    def _inflight_key(self, github_repo: str, github_issue_number: int) -> str:
        return github_issue_index_key(
            self._canonical_github(github_repo), int(github_issue_number)
        )

    def mark_reverse_create_inflight(
        self, github_repo: str, github_issue_number: int
    ) -> None:
        with self._lock:
            key = self._inflight_key(github_repo, github_issue_number)
            self._state.reverse_create_inflight[key] = _utc_now()
            self._deleted_inflight.discard(key)
            self._dirty = True

    def has_reverse_create_inflight(
        self, github_repo: str, github_issue_number: int
    ) -> bool:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            key = self._inflight_key(github_repo, github_issue_number)
            return key in self._state.reverse_create_inflight

    def clear_reverse_create_inflight(
        self, github_repo: str, github_issue_number: int
    ) -> None:
        with self._lock:
            self._clear_reverse_create_inflight_unlocked(
                github_repo, github_issue_number
            )

    def _clear_reverse_create_inflight_unlocked(
        self, github_repo: str, github_issue_number: int
    ) -> None:
        key = self._inflight_key(github_repo, github_issue_number)
        if key in self._state.reverse_create_inflight:
            self._state.reverse_create_inflight.pop(key, None)
            self._dirty = True
        self._deleted_inflight.add(key)

    def get_issue_by_github(
        self, github_repo: str, github_issue_number: int
    ) -> Optional[IssueMapping]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            for name in self._github_lookup_names(github_repo):
                gh_key = github_issue_index_key(name, github_issue_number)
                primary_key = self._state.github_issue_index.get(gh_key)
                if primary_key is None:
                    continue
                mapping = self._state.issues.get(primary_key)
                if mapping is None:
                    continue
                return self._migrate_issue_unlocked(mapping, primary_key)
            return None

    def set_issue_sync_meta(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        *,
        body_hash: str,
        last_write_source: str,
        last_write_at: str,
        field_hash: str | None = None,
        github_body_hash: str | None = None,
        gitcode_body_hash: str | None = None,
        title_hash: str | None = None,
    ) -> None:
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            mapping.body_hash = body_hash
            mapping.last_write_source = last_write_source
            mapping.last_write_at = last_write_at
            if github_body_hash is not None:
                mapping.github_body_hash = github_body_hash
            if gitcode_body_hash is not None:
                mapping.gitcode_body_hash = gitcode_body_hash
            if title_hash is not None:
                mapping.title_hash = title_hash
            if field_hash is not None:
                mapping.field_hash = field_hash
                mapping.field_write_at = _utc_now()
            mapping.updated_at = _utc_now()
            self._dirty = True

    def set_issue_title_meta(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        *,
        title_hash: str,
        last_write_source: str,
        last_write_at: str,
    ) -> None:
        """Record a title-only write without touching body hashes."""
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            mapping.title_hash = title_hash
            mapping.last_write_source = last_write_source
            mapping.last_write_at = last_write_at
            mapping.updated_at = _utc_now()
            self._dirty = True

    def set_issue_field_hash(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        field_hash: str,
        *,
        touch_reverse_write: bool = False,
    ) -> None:
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            mapping.field_hash = field_hash
            if touch_reverse_write:
                # Do not flip last_write_source (field-only reverse must keep
                # body-echo semantics). Stamp field_write_at for storm window.
                mapping.field_write_at = _utc_now()
            mapping.updated_at = _utc_now()
            self._dirty = True

    def set_reverse_seed_labels(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        labels: tuple[str, ...] | list[str],
    ) -> None:
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            mapping.reverse_seed_labels = tuple(labels)
            mapping.updated_at = _utc_now()
            self._dirty = True

    def discard_reverse_seed_label(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        name: str,
    ) -> None:
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            seed = tuple(mapping.reverse_seed_labels or ())
            if name not in seed:
                return
            mapping.reverse_seed_labels = tuple(item for item in seed if item != name)
            mapping.updated_at = _utc_now()
            self._dirty = True

    def set_issue_closed(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        *,
        closed: bool,
        closed_at: str | None = None,
    ) -> None:
        """Record close time for comment retention; clear on reopen."""
        with self._lock:
            mapping = self._get_issue_unlocked(gitcode_repo, gitcode_issue_number)
            if mapping is None:
                return
            if closed:
                mapping.closed_at = (closed_at or "").strip() or _utc_now()
            else:
                mapping.closed_at = ""
            mapping.updated_at = _utc_now()
            self._dirty = True

    def get_issue_by_id(
        self, gitcode_repo: str, issue_id: str
    ) -> Optional[IssueMapping]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            for name in self._gitcode_lookup_names(gitcode_repo):
                index_key = _issue_id_index_key(name, issue_id)
                primary_key = self._state.issue_id_index.get(index_key)
                if primary_key is None:
                    continue
                mapping = self._state.issues.get(primary_key)
                if mapping is None:
                    continue
                return self._migrate_issue_unlocked(mapping, primary_key)
            return None

    def get_comment(
        self, gitcode_repo: str, issue_number: int, comment_id: str
    ) -> Optional[CommentMapping]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            self._get_issue_unlocked(gitcode_repo, issue_number)
            for name in self._gitcode_lookup_names(gitcode_repo):
                item = self._state.comments.get(
                    comment_key(name, issue_number, comment_id)
                )
                if item is not None:
                    return item
            return None

    def put_comment(self, mapping: CommentMapping) -> None:
        with self._lock:
            mapping.gitcode_repo = self._canonical_gitcode(mapping.gitcode_repo)
            mapping.github_repo = self._canonical_github(mapping.github_repo)
            key = comment_key(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                mapping.gitcode_comment_id,
            )
            for name in self._gitcode_lookup_names(mapping.gitcode_repo):
                old_key = comment_key(
                    name,
                    mapping.gitcode_issue_number,
                    mapping.gitcode_comment_id,
                )
                if old_key != key and old_key in self._state.comments:
                    self._state.comments.pop(old_key, None)
                    self._deleted_comments.add(old_key)
                    self._locally_added_comments.discard(old_key)
            existing = self._state.comments.get(key)
            if (
                existing is not None
                and existing.github_repo
                and existing.github_comment_id
                and (
                    existing.github_repo != mapping.github_repo
                    or existing.github_comment_id != mapping.github_comment_id
                )
            ):
                old_gh = github_comment_index_key(
                    existing.github_repo, existing.github_comment_id
                )
                if self._state.github_comment_index.get(old_gh) == key:
                    del self._state.github_comment_index[old_gh]
            now = _utc_now()
            if not mapping.created_at:
                mapping.created_at = now
            mapping.updated_at = now
            self._state.comments[key] = mapping
            self._deleted_comments.discard(key)
            self._locally_added_comments.add(key)
            if mapping.github_repo and mapping.github_comment_id:
                gh_key = github_comment_index_key(
                    mapping.github_repo, mapping.github_comment_id
                )
                self._state.github_comment_index[gh_key] = key
            self._dirty = True

    def get_comment_by_github(
        self, github_repo: str, github_comment_id: int
    ) -> Optional[CommentMapping]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            for name in self._github_lookup_names(github_repo):
                gh_key = github_comment_index_key(name, github_comment_id)
                primary_key = self._state.github_comment_index.get(gh_key)
                if primary_key is None:
                    continue
                comment = self._state.comments.get(primary_key)
                if comment is None:
                    continue
                self._get_issue_unlocked(
                    comment.gitcode_repo, comment.gitcode_issue_number
                )
                canonical_key = comment_key(
                    self._canonical_gitcode(comment.gitcode_repo),
                    comment.gitcode_issue_number,
                    comment.gitcode_comment_id,
                )
                return self._state.comments.get(canonical_key, comment)
            return None

    def delete_comment(
        self, gitcode_repo: str, issue_number: int, comment_id: str
    ) -> None:
        with self._lock:
            mapping = None
            key = ""
            for name in self._gitcode_lookup_names(gitcode_repo):
                candidate = comment_key(name, issue_number, comment_id)
                item = self._state.comments.pop(candidate, None)
                self._deleted_comments.add(candidate)
                self._locally_added_comments.discard(candidate)
                if item is not None and mapping is None:
                    mapping = item
                    key = candidate
            if mapping is None:
                return
            if mapping.github_repo and mapping.github_comment_id:
                gh_key = github_comment_index_key(
                    mapping.github_repo, mapping.github_comment_id
                )
                if self._state.github_comment_index.get(gh_key) == key:
                    del self._state.github_comment_index[gh_key]
            self._dirty = True

    def prune_stale_comments(
        self,
        *,
        retention_days: int,
        now: datetime | None = None,
    ) -> CommentPruneStats:
        """For issues closed longer than ``retention_days``:

        1. Drop their comment mappings (PVC tombstones via ``_deleted_comments``).
        2. Compact issue rows (clear hashes / write meta; keep id pairing).

        Issue mappings are never deleted. ``retention_days <= 0`` disables both.
        """
        stats = CommentPruneStats()
        days = int(retention_days)
        if days <= 0:
            return stats
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        cutoff = current - timedelta(days=days)

        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            closed_keys: list[str] = []
            for key, mapping in self._state.issues.items():
                closed_at = _parse_iso_utc(mapping.closed_at)
                if closed_at is None:
                    continue
                stats.scanned_closed_issues += 1
                if closed_at <= cutoff:
                    closed_keys.append(key)

            if not closed_keys:
                return stats

            for key in closed_keys:
                mapping = self._state.issues.get(key)
                if mapping is None:
                    continue
                if _compact_closed_issue_fields(mapping):
                    stats.compacted_issues += 1

            closed_set = set(closed_keys)
            to_remove: list[str] = []
            for key, mapping in self._state.comments.items():
                parent = issue_key(mapping.gitcode_repo, mapping.gitcode_issue_number)
                if parent in closed_set:
                    to_remove.append(key)

            for key in to_remove:
                mapping = self._state.comments.pop(key, None)
                self._deleted_comments.add(key)
                self._locally_added_comments.discard(key)
                if mapping is None:
                    continue
                if mapping.github_repo and mapping.github_comment_id:
                    gh_key = github_comment_index_key(
                        mapping.github_repo, mapping.github_comment_id
                    )
                    if self._state.github_comment_index.get(gh_key) == key:
                        del self._state.github_comment_index[gh_key]
                stats.pruned_comments += 1

            if stats.any_changed:
                self._dirty = True
        return stats

    def maybe_prune_stale_comments(
        self,
        *,
        retention_days: int,
        min_interval_seconds: float = 3600.0,
        now: datetime | None = None,
        force: bool = False,
    ) -> CommentPruneStats:
        """Throttled wrapper around ``prune_stale_comments`` (default once/hour)."""
        days = int(retention_days)
        if days <= 0:
            return CommentPruneStats()
        interval = max(0.0, float(min_interval_seconds))
        mono = time.monotonic()
        with self._lock:
            if (
                not force
                and interval > 0
                and self._last_comment_prune_mono > 0
                and mono - self._last_comment_prune_mono < interval
            ):
                return CommentPruneStats()
            self._last_comment_prune_mono = mono
        return self.prune_stale_comments(retention_days=days, now=now)

    def set_comment_sync_meta(
        self,
        gitcode_repo: str,
        gitcode_issue_number: int,
        gitcode_comment_id: str,
        *,
        body_hash: str,
        last_write_source: str,
        last_write_at: str,
        github_body_hash: str | None = None,
        gitcode_body_hash: str | None = None,
    ) -> None:
        with self._lock:
            mapping = self._state.comments.get(
                comment_key(gitcode_repo, gitcode_issue_number, gitcode_comment_id)
            )
            if mapping is None:
                return
            mapping.body_hash = body_hash
            mapping.last_write_source = last_write_source
            mapping.last_write_at = last_write_at
            if github_body_hash is not None:
                mapping.github_body_hash = github_body_hash
            if gitcode_body_hash is not None:
                mapping.gitcode_body_hash = gitcode_body_hash
            mapping.updated_at = _utc_now()
            self._dirty = True

    def mark_delivery(self, delivery_id: str) -> None:
        with self._lock:
            if not delivery_id:
                return
            deliveries = self._state.processed_deliveries
            if delivery_id in deliveries:
                deliveries.remove(delivery_id)
            deliveries.append(delivery_id)
            overflow = len(deliveries) - MAX_PROCESSED_DELIVERIES
            if overflow > 0:
                del deliveries[:overflow]
            self._dirty = True

    def seen_delivery(self, delivery_id: str) -> bool:
        with self._lock:
            if not delivery_id:
                return False
            self._sync_from_disk_if_stale_unlocked()
            return delivery_id in self._state.processed_deliveries

    def pending_count(
        self,
        *,
        local_only: bool = False,
        mirror_map: "MirrorMap | None" = None,
    ) -> int:
        return len(
            self.list_open_pendings(local_only=local_only, mirror_map=mirror_map)
        )

    def pending_is_full(self, *, mirror_map: "MirrorMap | None" = None) -> bool:
        """True when this instance's local pending budget is exhausted.

        On a shared PVC, only count pendings whose repo is in ``mirror_map`` so
        peer backlog cannot 503 an idle environment.
        """
        return (
            self.pending_count(local_only=True, mirror_map=mirror_map)
            >= self._pending_webhook_max
        )

    def add_pending_webhook(self, item: PendingWebhook) -> None:
        with self._lock:
            if not item.created_at:
                item.created_at = _utc_now()
            self._state.pending_webhooks[item.pending_id] = item
            self._locally_added_pendings.add(item.pending_id)
            self._dirty = True

    def get_pending_webhook(self, pending_id: str) -> Optional[PendingWebhook]:
        with self._lock:
            return self._state.pending_webhooks.get(pending_id)

    def list_open_pendings(
        self,
        *,
        local_only: bool = False,
        mirror_map: "MirrorMap | None" = None,
    ) -> list[PendingWebhook]:
        with self._lock:
            self._sync_from_disk_if_stale_unlocked()
            items = [
                item
                for item in self._state.pending_webhooks.values()
                if item.status in {"pending", "scheduled"}
            ]
            if local_only:
                items = [
                    item
                    for item in items
                    if self.owns_pending(item, mirror_map=mirror_map)
                ]
            return items

    def mark_pending_scheduled(self, pending_id: str) -> None:
        with self._lock:
            item = self._state.pending_webhooks.get(pending_id)
            if item is None:
                return
            item.status = "scheduled"
            item.next_retry_at = ""
            self._dirty = True

    def mark_pending_done(self, pending_id: str) -> None:
        with self._lock:
            item = self._state.pending_webhooks.pop(pending_id, None)
            if item is not None:
                self._deleted_pendings.add(pending_id)
                self._locally_added_pendings.discard(pending_id)
                self._dirty = True
            elif pending_id:
                # Memory already dropped it; still tombstone so merge-on-save
                # does not resurrect the durable copy from disk.
                self._deleted_pendings.add(pending_id)
                self._locally_added_pendings.discard(pending_id)
                self._dirty = True

    def bump_pending_attempt(self, pending_id: str) -> None:
        with self._lock:
            item = self._state.pending_webhooks.get(pending_id)
            if item is None:
                return
            item.attempts += 1
            self._dirty = True

    def mark_pending_rate_limited(self, pending_id: str) -> None:
        """Record that this attempt failed on a provider quota, not on our bug."""
        with self._lock:
            item = self._state.pending_webhooks.get(pending_id)
            if item is None:
                return
            item.rate_limited_attempts = min(
                item.attempts, item.rate_limited_attempts + 1
            )
            self._dirty = True

    def pending_is_ready(
        self, item: PendingWebhook, *, now: datetime | None = None
    ) -> bool:
        """True when status is open and any backoff window has elapsed."""
        if item.status not in {"pending", "scheduled"}:
            return False
        raw = (item.next_retry_at or "").strip()
        if not raw:
            return True
        try:
            retry_at = datetime.fromisoformat(raw)
        except ValueError:
            return True
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        return current >= retry_at

    def requeue_pending(
        self, pending_id: str, *, delay_seconds: float = 0.0
    ) -> None:
        with self._lock:
            item = self._state.pending_webhooks.get(pending_id)
            if item is None:
                return
            item.status = "pending"
            delay = max(0.0, float(delay_seconds))
            if delay > 0:
                item.next_retry_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay)
                ).isoformat()
            else:
                item.next_retry_at = ""
            self._dirty = True


def get_state_store(
    path: Path,
    *,
    reload_on_save: bool = True,
    pretty_json: bool = False,
    pending_webhook_max: int = DEFAULT_PENDING_WEBHOOK_MAX,
    mirror_map: "MirrorMap | None" = None,
) -> StateStore:
    key = str(path.resolve())
    with _STATE_STORE_GUARD:
        existing = _STATE_STORES.get(key)
        if existing is not None:
            return existing
        store = StateStore(
            path,
            reload_on_save=reload_on_save,
            pretty_json=pretty_json,
            pending_webhook_max=pending_webhook_max,
            mirror_map=mirror_map,
        )
        _STATE_STORES[key] = store
        return store


def reset_state_stores() -> None:
    with _STATE_STORE_GUARD:
        _STATE_STORES.clear()
