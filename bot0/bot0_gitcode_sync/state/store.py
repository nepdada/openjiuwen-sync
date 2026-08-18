"""Persistent idempotency records for Bot 0."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional, TYPE_CHECKING

from shared.logging.console import log
from shared.state_lock import exclusive_file_lock
from shared.utils.sha import normalize_sha

if TYPE_CHECKING:
    from shared.config.mirror_map import MirrorMap

COMMENT_SYNC_STATUS_PENDING = "pending"
COMMENT_SYNC_STATUS_PARTIAL = "partial"
COMMENT_SYNC_STATUS_DONE = "done"
COMMENT_SYNC_STATUS_FAILED = "failed"

_ACTIVE_COMMENT_SYNC_STATUSES = frozenset(
    {COMMENT_SYNC_STATUS_PENDING, COMMENT_SYNC_STATUS_PARTIAL},
)
_TERMINAL_COMMENT_SYNC_STATUSES = frozenset(
    {COMMENT_SYNC_STATUS_DONE, COMMENT_SYNC_STATUS_FAILED},
)

_shared_stores: dict[str, "StateStore"] = {}
_shared_stores_guard = threading.Lock()


def get_state_store(
    path: Path, *, mirror_map: "MirrorMap | None" = None
) -> "StateStore":
    """Return a process-wide shared ``StateStore`` for ``path``.

    Serve/poll handlers and the comment worker should use this so concurrent
    work shares one in-memory snapshot slot instead of each constructing a
    full ``Bot0State``. Disk RMW under flock is unchanged (still correct
    across processes).
    """
    key = str(path.expanduser().resolve())
    with _shared_stores_guard:
        store = _shared_stores.get(key)
        if store is None:
            store = StateStore(path, mirror_map=mirror_map)
            _shared_stores[key] = store
        elif mirror_map is not None and store._mirror_map is None:
            store._mirror_map = mirror_map
        return store


def reset_shared_state_stores() -> None:
    """Drop process-wide store cache (tests only)."""
    with _shared_stores_guard:
        _shared_stores.clear()


@dataclass
class SyncRecord:
    repo: str
    mr_id: int
    merge_sha: str
    target_branch: str
    github_push_sha: str = ""
    github_repo: str = ""
    github_pr: Optional[int] = None
    processed_at: str = ""
    duration_seconds: float = 0.0


@dataclass
class NativeExportRecord:
    gitcode_repo: str
    merge_request_id: int
    merge_commit_sha: str
    github_repo: str
    github_fork_repo: str = ""
    github_pr_number: Optional[int] = None
    github_export_branch: str = ""
    export_status: str = ""
    merge_method: str = ""
    processed_at: str = ""
    synced_comments: dict[str, str] = field(default_factory=dict)
    review_comment_ids: list[str] = field(default_factory=list)


@dataclass
class CommentSyncJob:
    job_key: str
    gitcode_repo: str
    gitcode_mr: int
    merge_sha: str
    github_repo: str
    github_pr: int
    status: str = COMMENT_SYNC_STATUS_PENDING
    attempts: int = 0
    created_at: str = ""
    updated_at: str = ""
    last_error: Optional[str] = None
    synced_comments: dict[str, str] = field(default_factory=dict)


@dataclass
class Bot0State:
    processed: dict[str, SyncRecord] = field(default_factory=dict)
    native_exports: dict[str, NativeExportRecord] = field(default_factory=dict)
    comment_sync_jobs: dict[str, CommentSyncJob] = field(default_factory=dict)


@dataclass
class StatePruneStats:
    removed_native_exports: int = 0
    removed_comment_sync_jobs: int = 0

    @property
    def any_removed(self) -> bool:
        return (self.removed_native_exports + self.removed_comment_sync_jobs) > 0


def _parse_utc_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_older_than(value: Optional[str], cutoff: datetime) -> bool:
    parsed = _parse_utc_iso(value)
    if parsed is None:
        return False
    return parsed < cutoff


class StateStore:
    def __init__(self, path: Path, *, mirror_map: "MirrorMap | None" = None) -> None:
        self._path = path
        self._mirror_map = mirror_map
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._exclusive():
            self._state = self._load_unlocked()

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with exclusive_file_lock(self._path):
            yield

    def _load_unlocked(self) -> Bot0State:
        if not self._path.is_file():
            return Bot0State()
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        processed = {
            key: SyncRecord(**value)
            for key, value in (raw.get("processed") or {}).items()
        }
        native_exports = {
            key: NativeExportRecord(**value)
            for key, value in (raw.get("native_exports") or {}).items()
        }
        comment_sync_jobs = {
            key: CommentSyncJob(**value)
            for key, value in (raw.get("comment_sync_jobs") or {}).items()
        }
        return Bot0State(
            processed=processed,
            native_exports=native_exports,
            comment_sync_jobs=comment_sync_jobs,
        )

    def _write_unlocked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "processed": {
                key: asdict(record) for key, record in self._state.processed.items()
            },
            "native_exports": {
                key: asdict(record) for key, record in self._state.native_exports.items()
            },
            "comment_sync_jobs": {
                key: asdict(record) for key, record in self._state.comment_sync_jobs.items()
            },
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            suffix=".tmp",
            dir=self._path.parent,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(payload, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.write("\n")
            os.replace(tmp_name, self._path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def _reload_unlocked(self) -> None:
        self._state = self._load_unlocked()

    def save(self) -> None:
        """No-op: mutations already persist under flock.

        Kept for call-site compatibility. Do not use ``save()`` to flush
        in-memory edits — every mutator reloads, updates, and writes.
        """
        return

    def canonicalize_all(self, *, dry_run: bool = False) -> dict[str, object]:
        """Move former-name keys to the current map names. ``dry_run`` does not write."""
        stats: dict[str, object] = {
            "moved": 0,
            "collisions": 0,
            "unchanged": 0,
            "dry_run": dry_run,
        }
        with self._exclusive():
            self._reload_unlocked()
            changed = False
            changed |= self._canonicalize_alias_table(
                self._state.processed,
                rewrite=self._rewrite_sync_record,
                label="processed",
                stats=stats,
            )
            changed |= self._canonicalize_alias_table(
                self._state.native_exports,
                rewrite=self._rewrite_native_export,
                label="native_export",
                stats=stats,
            )
            changed |= self._canonicalize_alias_table(
                self._state.comment_sync_jobs,
                rewrite=self._rewrite_comment_job,
                label="comment_job",
                stats=stats,
            )
            if changed and not dry_run:
                self._write_unlocked()
        return stats

    def _canonicalize_alias_table(
        self,
        mapping: dict,
        *,
        rewrite,
        label: str,
        stats: dict[str, object],
    ) -> bool:
        changed = False
        seen: set[str] = set()
        for key in list(mapping):
            aliases = self._alias_keys(key)
            canonical = aliases[0]
            if canonical in seen:
                continue
            seen.add(canonical)
            if aliases == (key,):
                stats["unchanged"] = int(stats["unchanged"]) + 1
                continue
            found = [item for item in aliases if item in mapping]
            if canonical in mapping and any(item != canonical for item in found):
                log(
                    "bot0",
                    f"rename_collision {label} {canonical} and {found[0]}; "
                    "keeping both",
                )
                stats["collisions"] = int(stats["collisions"]) + 1
                continue
            migrated, did = self._migrate_mapping_key(
                mapping,
                key,
                rewrite=rewrite,
                label=label,
            )
            if did:
                stats["moved"] = int(stats["moved"]) + 1
                changed = True
            else:
                stats["unchanged"] = int(stats["unchanged"]) + 1
        return changed

    @staticmethod
    def dedup_key(*, repo: str, mr_id: int, merge_sha: str) -> str:
        return f"{repo}:{mr_id}:{merge_sha}"

    @staticmethod
    def comment_sync_job_key(*, gitcode_repo: str, gitcode_mr: int, merge_sha: str) -> str:
        return f"{gitcode_repo}:{gitcode_mr}:{normalize_sha(merge_sha)}"

    def _alias_keys(self, key: str) -> tuple[str, ...]:
        rest, sep, sha = key.rpartition(":")
        if not sep:
            return (key,)
        repo, sep2, mr = rest.rpartition(":")
        if not sep2 or "/" not in repo or ":" in repo:
            return (key,)
        try:
            int(mr)
        except ValueError:
            return (key,)
        mm = self._mirror_map
        if mm is None or not mm.involved_gitcode(repo):
            return (key,)
        return tuple(f"{name}:{mr}:{sha}" for name in mm.lookup_names_gitcode(repo))

    def _canonical_gitcode(self, repo: str) -> str:
        mm = self._mirror_map
        if mm is None:
            return repo
        return mm.canonicalize_gitcode(repo)

    def _canonical_github(self, repo: str) -> str:
        mm = self._mirror_map
        if mm is None:
            return repo
        return mm.canonicalize_github(repo)

    def _migrate_mapping_key(
        self,
        mapping: dict,
        key: str,
        *,
        rewrite,
        label: str,
    ) -> tuple[str | None, bool]:
        keys = self._alias_keys(key)
        canonical_key = keys[0]
        found = [item for item in keys if item in mapping]
        if not found:
            return None, False
        if canonical_key in mapping and any(item != canonical_key for item in found):
            log(
                "bot0",
                f"rename_collision {label} {canonical_key} and {found[0]}; keeping both",
            )
            return canonical_key, False
        found_key = found[0]
        record = mapping[found_key]
        rewrite(record)
        if found_key != canonical_key:
            mapping.pop(found_key, None)
            log("bot0", f"renamed {label} {found_key} -> {canonical_key}")
            mapping[canonical_key] = record
            return canonical_key, True
        mapping[canonical_key] = record
        return canonical_key, False

    def _rewrite_sync_record(self, record: SyncRecord) -> None:
        record.repo = self._canonical_gitcode(record.repo)
        record.github_repo = self._canonical_github(record.github_repo)

    def _rewrite_native_export(self, record: NativeExportRecord) -> None:
        record.gitcode_repo = self._canonical_gitcode(record.gitcode_repo)
        record.github_repo = self._canonical_github(record.github_repo)

    def _rewrite_comment_job(self, record: CommentSyncJob) -> None:
        record.gitcode_repo = self._canonical_gitcode(record.gitcode_repo)
        record.github_repo = self._canonical_github(record.github_repo)
        record.job_key = self.comment_sync_job_key(
            gitcode_repo=record.gitcode_repo,
            gitcode_mr=record.gitcode_mr,
            merge_sha=record.merge_sha,
        )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def is_processed(self, key: str) -> bool:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.processed,
                key,
                rewrite=self._rewrite_sync_record,
                label="processed",
            )
            if changed:
                self._write_unlocked()
            return migrated is not None

    def get_record(self, key: str) -> Optional[SyncRecord]:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.processed,
                key,
                rewrite=self._rewrite_sync_record,
                label="processed",
            )
            if changed:
                self._write_unlocked()
            if migrated is None:
                return None
            return self._state.processed.get(migrated)

    def mark_processed(self, key: str, record: SyncRecord) -> None:
        with self._exclusive():
            self._reload_unlocked()
            self._rewrite_sync_record(record)
            canonical = self._alias_keys(key)[0]
            for alias in self._alias_keys(canonical):
                if alias != canonical:
                    self._state.processed.pop(alias, None)
            self._state.processed[canonical] = record
            self._write_unlocked()

    def clear_processed(self, key: str) -> bool:
        """Remove one idempotency key if present. Returns True when removed."""
        with self._exclusive():
            self._reload_unlocked()
            removed = False
            for alias in self._alias_keys(key):
                if alias in self._state.processed:
                    del self._state.processed[alias]
                    removed = True
            if removed:
                self._write_unlocked()
            return removed

    def get_native_export(self, key: str) -> Optional[NativeExportRecord]:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.native_exports,
                key,
                rewrite=self._rewrite_native_export,
                label="native_export",
            )
            if changed:
                self._write_unlocked()
            if migrated is None:
                return None
            return self._state.native_exports.get(migrated)

    def mark_native_export(self, key: str, record: NativeExportRecord) -> None:
        with self._exclusive():
            self._reload_unlocked()
            self._rewrite_native_export(record)
            canonical = self._alias_keys(key)[0]
            for alias in self._alias_keys(canonical):
                if alias != canonical:
                    self._state.native_exports.pop(alias, None)
            self._state.native_exports[canonical] = record
            self._write_unlocked()

    def get_native_export_synced_comments(self, key: str) -> dict[str, str]:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.native_exports,
                key,
                rewrite=self._rewrite_native_export,
                label="native_export",
            )
            if changed:
                self._write_unlocked()
            if migrated is None:
                return {}
            record = self._state.native_exports.get(migrated)
            if record is None:
                return {}
            return dict(record.synced_comments)

    def is_native_export_review_comment(self, key: str, gitcode_comment_id: str) -> bool:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.native_exports,
                key,
                rewrite=self._rewrite_native_export,
                label="native_export",
            )
            if changed:
                self._write_unlocked()
            if migrated is None:
                return False
            record = self._state.native_exports.get(migrated)
            if record is None:
                return False
            return gitcode_comment_id in record.review_comment_ids

    def mark_native_export_comment_synced(
        self,
        key: str,
        gitcode_comment_id: str,
        github_comment_id: int,
        *,
        is_review: bool,
    ) -> None:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.native_exports,
                key,
                rewrite=self._rewrite_native_export,
                label="native_export",
            )
            if migrated is None:
                return
            record = self._state.native_exports.get(migrated)
            if record is None:
                return
            record.synced_comments[gitcode_comment_id] = str(github_comment_id)
            if is_review and gitcode_comment_id not in record.review_comment_ids:
                record.review_comment_ids.append(gitcode_comment_id)
            self._write_unlocked()

    def get_comment_sync_job(self, job_key: str) -> Optional[CommentSyncJob]:
        with self._exclusive():
            self._reload_unlocked()
            migrated, changed = self._migrate_mapping_key(
                self._state.comment_sync_jobs,
                job_key,
                rewrite=self._rewrite_comment_job,
                label="comment_sync_job",
            )
            if changed:
                self._write_unlocked()
            if migrated is None:
                return None
            return self._state.comment_sync_jobs.get(migrated)

    def upsert_comment_sync_job(
        self,
        *,
        job_key: str,
        gitcode_repo: str,
        gitcode_mr: int,
        merge_sha: str,
        github_repo: str,
        github_pr: int,
    ) -> CommentSyncJob:
        now = self._now_iso()
        gitcode_repo = self._canonical_gitcode(gitcode_repo)
        github_repo = self._canonical_github(github_repo)
        job_key = self.comment_sync_job_key(
            gitcode_repo=gitcode_repo,
            gitcode_mr=gitcode_mr,
            merge_sha=merge_sha,
        )
        with self._exclusive():
            self._reload_unlocked()
            for alias in self._alias_keys(job_key):
                if alias != job_key:
                    self._state.comment_sync_jobs.pop(alias, None)
            existing = self._state.comment_sync_jobs.get(job_key)
            if existing is None:
                job = CommentSyncJob(
                    job_key=job_key,
                    gitcode_repo=gitcode_repo,
                    gitcode_mr=gitcode_mr,
                    merge_sha=normalize_sha(merge_sha),
                    github_repo=github_repo,
                    github_pr=github_pr,
                    status=COMMENT_SYNC_STATUS_PENDING,
                    attempts=0,
                    created_at=now,
                    updated_at=now,
                )
                self._state.comment_sync_jobs[job_key] = job
                self._write_unlocked()
                return job

            existing.github_repo = github_repo
            existing.github_pr = github_pr
            existing.updated_at = now
            if existing.status == COMMENT_SYNC_STATUS_FAILED:
                existing.status = COMMENT_SYNC_STATUS_PENDING
                existing.last_error = None
            self._write_unlocked()
            return existing

    def list_pending_comment_sync_jobs(self, limit: int) -> list[CommentSyncJob]:
        with self._exclusive():
            self._reload_unlocked()
            jobs = [
                job
                for job in self._state.comment_sync_jobs.values()
                if job.status in _ACTIVE_COMMENT_SYNC_STATUSES
            ]
        jobs.sort(key=lambda item: (item.created_at, item.job_key))
        return jobs[: max(limit, 0)]

    def is_comment_synced(self, job_key: str, gitcode_comment_id: str) -> bool:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return False
            return gitcode_comment_id in job.synced_comments

    def record_synced_comment(
        self,
        job_key: str,
        gitcode_comment_id: str,
        github_comment_id: int | str,
    ) -> None:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.synced_comments[gitcode_comment_id] = str(github_comment_id)
            job.updated_at = self._now_iso()
            job.last_error = None
            self._write_unlocked()

    def increment_comment_sync_attempts(self, job_key: str) -> int:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return 0
            job.attempts += 1
            job.updated_at = self._now_iso()
            self._write_unlocked()
            return job.attempts

    def mark_comment_sync_job_done(self, job_key: str) -> None:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_DONE
            job.last_error = None
            job.updated_at = self._now_iso()
            self._write_unlocked()

    def mark_comment_sync_job_partial(self, job_key: str, error: str) -> None:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_PARTIAL
            job.last_error = error
            job.updated_at = self._now_iso()
            self._write_unlocked()

    def mark_comment_sync_job_failed(self, job_key: str, error: str) -> None:
        with self._exclusive():
            self._reload_unlocked()
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_FAILED
            job.last_error = error
            job.updated_at = self._now_iso()
            self._write_unlocked()

    def prune_stale_state(self, *, retention_days: int) -> StatePruneStats:
        """Drop aged terminal export/comment records.

        ``processed`` idempotency keys are never age-deleted: poll and manual
        replays must keep skipping already-handled merges. ``native_exports``
        are kept until the matching key is in ``processed`` (and no active
        comment job), so export-then-sync-failure retries can resume. 
        ``retention_days <= 0`` disables this pass.
        """
        stats = StatePruneStats()
        days = int(retention_days)
        if days <= 0:
            return stats
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        with self._exclusive():
            self._reload_unlocked()
            changed = False

            active_export_keys = {
                job.job_key
                for job in self._state.comment_sync_jobs.values()
                if job.status in _ACTIVE_COMMENT_SYNC_STATUSES
            }
            for key, record in list(self._state.native_exports.items()):
                # Keep exports while a comment job for the same dedup key is still active.
                if key in active_export_keys:
                    continue
                # Keep exports until the merge is marked processed — otherwise a
                # retry after export-then-sync-failure can create a second GitHub PR.
                if key not in self._state.processed:
                    continue
                if _is_older_than(record.processed_at, cutoff):
                    del self._state.native_exports[key]
                    stats.removed_native_exports += 1
                    changed = True

            for key, job in list(self._state.comment_sync_jobs.items()):
                if job.status not in _TERMINAL_COMMENT_SYNC_STATUSES:
                    continue
                stamp = job.updated_at or job.created_at
                if _is_older_than(stamp, cutoff):
                    del self._state.comment_sync_jobs[key]
                    stats.removed_comment_sync_jobs += 1
                    changed = True

            if changed:
                self._write_unlocked()
        return stats
