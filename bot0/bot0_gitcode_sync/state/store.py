"""Persistent idempotency records for Bot 0."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from shared.utils.sha import normalize_sha

COMMENT_SYNC_STATUS_PENDING = "pending"
COMMENT_SYNC_STATUS_PARTIAL = "partial"
COMMENT_SYNC_STATUS_DONE = "done"
COMMENT_SYNC_STATUS_FAILED = "failed"

_ACTIVE_COMMENT_SYNC_STATUSES = frozenset(
    {COMMENT_SYNC_STATUS_PENDING, COMMENT_SYNC_STATUS_PARTIAL},
)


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


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> Bot0State:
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

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "processed": {key: asdict(record) for key, record in self._state.processed.items()},
                "native_exports": {
                    key: asdict(record) for key, record in self._state.native_exports.items()
                },
                "comment_sync_jobs": {
                    key: asdict(record) for key, record in self._state.comment_sync_jobs.items()
                },
            }
            self._path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    @staticmethod
    def dedup_key(*, repo: str, mr_id: int, merge_sha: str) -> str:
        return f"{repo}:{mr_id}:{merge_sha}"

    @staticmethod
    def comment_sync_job_key(*, gitcode_repo: str, gitcode_mr: int, merge_sha: str) -> str:
        return f"{gitcode_repo}:{gitcode_mr}:{normalize_sha(merge_sha)}"

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def is_processed(self, key: str) -> bool:
        with self._lock:
            return key in self._state.processed

    def get_record(self, key: str) -> Optional[SyncRecord]:
        with self._lock:
            return self._state.processed.get(key)

    def mark_processed(self, key: str, record: SyncRecord) -> None:
        with self._lock:
            self._state.processed[key] = record

    def get_native_export(self, key: str) -> Optional[NativeExportRecord]:
        with self._lock:
            return self._state.native_exports.get(key)

    def mark_native_export(self, key: str, record: NativeExportRecord) -> None:
        with self._lock:
            self._state.native_exports[key] = record

    def get_native_export_synced_comments(self, key: str) -> dict[str, str]:
        with self._lock:
            record = self._state.native_exports.get(key)
            if record is None:
                return {}
            return dict(record.synced_comments)

    def is_native_export_review_comment(self, key: str, gitcode_comment_id: str) -> bool:
        with self._lock:
            record = self._state.native_exports.get(key)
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
        with self._lock:
            record = self._state.native_exports.get(key)
            if record is None:
                return
            record.synced_comments[gitcode_comment_id] = str(github_comment_id)
            if is_review and gitcode_comment_id not in record.review_comment_ids:
                record.review_comment_ids.append(gitcode_comment_id)

    def get_comment_sync_job(self, job_key: str) -> Optional[CommentSyncJob]:
        with self._lock:
            return self._state.comment_sync_jobs.get(job_key)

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
        with self._lock:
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
                return job

            existing.github_repo = github_repo
            existing.github_pr = github_pr
            existing.updated_at = now
            if existing.status == COMMENT_SYNC_STATUS_FAILED:
                existing.status = COMMENT_SYNC_STATUS_PENDING
                existing.last_error = None
            return existing

    def list_pending_comment_sync_jobs(self, limit: int) -> list[CommentSyncJob]:
        with self._lock:
            jobs = [
                job
                for job in self._state.comment_sync_jobs.values()
                if job.status in _ACTIVE_COMMENT_SYNC_STATUSES
            ]
        jobs.sort(key=lambda item: (item.created_at, item.job_key))
        return jobs[: max(limit, 0)]

    def is_comment_synced(self, job_key: str, gitcode_comment_id: str) -> bool:
        with self._lock:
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
        with self._lock:
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.synced_comments[gitcode_comment_id] = str(github_comment_id)
            job.updated_at = self._now_iso()
            job.last_error = None

    def increment_comment_sync_attempts(self, job_key: str) -> int:
        with self._lock:
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return 0
            job.attempts += 1
            job.updated_at = self._now_iso()
            return job.attempts

    def mark_comment_sync_job_done(self, job_key: str) -> None:
        with self._lock:
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_DONE
            job.last_error = None
            job.updated_at = self._now_iso()

    def mark_comment_sync_job_partial(self, job_key: str, error: str) -> None:
        with self._lock:
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_PARTIAL
            job.last_error = error
            job.updated_at = self._now_iso()

    def mark_comment_sync_job_failed(self, job_key: str, error: str) -> None:
        with self._lock:
            job = self._state.comment_sync_jobs.get(job_key)
            if job is None:
                return
            job.status = COMMENT_SYNC_STATUS_FAILED
            job.last_error = error
            job.updated_at = self._now_iso()
