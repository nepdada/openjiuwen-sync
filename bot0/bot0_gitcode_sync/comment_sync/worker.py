"""Background worker that resumes GitCode MR comment sync jobs."""

from __future__ import annotations

import threading
import time
import traceback
from typing import Optional

from gitcode_api import GitCode

from bot0_gitcode_sync.comment_sync.filter import collect_background_sync_comments
from bot0_gitcode_sync.comment_sync.format import (
    extract_synced_ids_from_github_comments,
    format_sync_comment,
)
from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.github_auth import resolve_github_token
from bot0_gitcode_sync.github_client import GitHubSyncClient
from bot0_gitcode_sync.state.store import (
    COMMENT_SYNC_STATUS_DONE,
    COMMENT_SYNC_STATUS_FAILED,
    CommentSyncJob,
    StateStore,
    get_state_store,
)
from bot0_gitcode_sync.state_prune import prune_bot0_state
from shared.gitcode_comments.loader import list_merge_request_comments
from shared.gitcode_comments.rules import GitCodeComment
from shared.logging.console import log
from shared.retry import is_transient_github_error, retry_call


class CommentSyncWorker:
    def __init__(
        self,
        config: Bot0Config,
        *,
        store: Optional[StateStore] = None,
    ) -> None:
        self._config = config
        self._store = store
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self._config.comment_sync_enabled or not self._config.comment_sync_worker_enabled:
            log("bot0", "comment sync worker disabled")
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._loop,
            name="bot0-comment-sync-worker",
            daemon=True,
        )
        self._thread.start()
        log(
            "bot0",
            f"comment sync worker started interval={self._config.comment_sync_interval_seconds}s "
            f"batch_size={self._config.comment_sync_batch_size} "
            f"max_comments={self._config.comment_sync_max_comments}",
        )

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                log("bot0", f"comment sync worker cycle failed\n{traceback.format_exc()}")
            if self._stop.wait(self._config.comment_sync_interval_seconds):
                break

    def run_once(self) -> int:
        store = self._store or get_state_store(
            self._config.state_file, mirror_map=self._config.mirror_map
        )
        prune_bot0_state(store, retention_days=self._config.state_prune_retention_days)
        jobs = store.list_pending_comment_sync_jobs(limit=50)
        if not jobs:
            return 0

        processed = 0
        with GitCode(api_key=self._config.gitcode_token) as gitcode, GitHubSyncClient(
            lambda: resolve_github_token(self._config),
        ) as github:
            for job in jobs:
                try:
                    self._process_job(store, gitcode, github, job)
                    processed += 1
                except Exception:
                    log(
                        "bot0",
                        f"comment sync job failed job_key={job.job_key}\n{traceback.format_exc()}",
                    )
                    attempts = store.increment_comment_sync_attempts(job.job_key)
                    if attempts >= self._config.comment_sync_max_attempts:
                        store.mark_comment_sync_job_failed(
                            job.job_key,
                            "worker_exception",
                        )
                    else:
                        store.mark_comment_sync_job_partial(job.job_key, "worker_exception")
        return processed

    def _process_job(
        self,
        store: StateStore,
        gitcode: GitCode,
        github: GitHubSyncClient,
        job: CommentSyncJob,
    ) -> None:
        attempts = store.increment_comment_sync_attempts(job.job_key)
        if attempts > self._config.comment_sync_max_attempts:
            store.mark_comment_sync_job_failed(job.job_key, "max_attempts_exceeded")
            log(
                "bot0",
                f"comment sync job failed (max attempts) job_key={job.job_key}",
            )
            return

        owner, repo = _split_repo(job.gitcode_repo)
        try:
            max_comments = self._config.comment_sync_max_comments
            all_comments = list_merge_request_comments(
                gitcode,
                owner=owner,
                repo=repo,
                mr_number=job.gitcode_mr,
                max_comments=max_comments if max_comments > 0 else None,
            )
        except Exception as exc:
            store.mark_comment_sync_job_partial(job.job_key, f"load_gitcode_comments:{exc}")
            return

        syncable = collect_background_sync_comments(
            all_comments,
            mode=self._config.comment_sync_mode,
            include_bot_comments=self._config.comment_sync_include_bot_comments,
            skip_system_messages=self._config.comment_sync_skip_system_messages,
            apply_transport_filters=self._config.comment_sync_transport_filters,
        )
        if not syncable:
            store.mark_comment_sync_job_done(job.job_key)
            log("bot0", f"comment sync job done (no syncable comments) job_key={job.job_key}")
            return

        self._backfill_from_github(store, github, job)
        pending = [item for item in syncable if not store.is_comment_synced(job.job_key, item.comment_id)]
        if not pending:
            store.mark_comment_sync_job_done(job.job_key)
            log("bot0", f"comment sync job done job_key={job.job_key}")
            return

        github_by_gitcode = self._github_comment_map(store, job.job_key)
        posted = 0
        errors = 0
        for comment in pending[: self._config.comment_sync_batch_size]:
            try:
                github_comment_id = self._post_issue_comment(
                    github,
                    job=job,
                    comment=comment,
                    github_by_gitcode=github_by_gitcode,
                )
            except Exception as exc:
                errors += 1
                store.mark_comment_sync_job_partial(
                    job.job_key,
                    f"post_comment:{comment.comment_id}:{exc}",
                )
                log(
                    "bot0",
                    f"comment sync post failed job_key={job.job_key} "
                    f"gitcode_comment={comment.comment_id}\n{traceback.format_exc()}",
                )
                continue

            store.record_synced_comment(job.job_key, comment.comment_id, github_comment_id)
            github_by_gitcode[comment.comment_id] = int(github_comment_id)
            posted += 1

        remaining = [
            item
            for item in syncable
            if not store.is_comment_synced(job.job_key, item.comment_id)
        ]
        if not remaining:
            store.mark_comment_sync_job_done(job.job_key)
            log(
                "bot0",
                f"comment sync job done job_key={job.job_key} posted={posted}",
            )
            return

        if posted == 0 and errors > 0:
            if attempts >= self._config.comment_sync_max_attempts:
                store.mark_comment_sync_job_failed(job.job_key, "post_failed")
            return

        log(
            "bot0",
            f"comment sync job partial job_key={job.job_key} posted={posted} "
            f"remaining={len(remaining)}",
        )

    def _backfill_from_github(
        self,
        store: StateStore,
        github: GitHubSyncClient,
        job: CommentSyncJob,
    ) -> None:
        try:
            existing = github.list_issue_comments(job.github_repo, job.github_pr)
        except Exception as exc:
            log(
                "bot0",
                f"comment sync github backfill failed job_key={job.job_key}: {exc}",
            )
            return

        discovered = extract_synced_ids_from_github_comments(
            existing,
            marker=self._config.comment_sync_marker,
        )
        for gitcode_id, github_id in discovered.items():
            if store.is_comment_synced(job.job_key, gitcode_id):
                continue
            store.record_synced_comment(job.job_key, gitcode_id, github_id)

    @staticmethod
    def _github_comment_map(store: StateStore, job_key: str) -> dict[str, int]:
        job = store.get_comment_sync_job(job_key)
        if job is None:
            return {}
        mapping: dict[str, int] = {}
        for gitcode_id, github_id in job.synced_comments.items():
            if str(github_id).isdigit():
                mapping[gitcode_id] = int(github_id)
        return mapping

    def _post_issue_comment(
        self,
        github: GitHubSyncClient,
        *,
        job: CommentSyncJob,
        comment: GitCodeComment,
        github_by_gitcode: dict[str, int],
    ) -> int:
        in_reply_to: Optional[int] = None
        if comment.parent_comment_id:
            in_reply_to = github_by_gitcode.get(comment.parent_comment_id)

        body = format_sync_comment(
            marker=self._config.comment_sync_marker,
            gitcode_comment_id=comment.comment_id,
            body=comment.body,
        )

        def _create() -> int:
            return github.create_pr_comment(
                job.github_repo,
                job.github_pr,
                body,
                in_reply_to=in_reply_to,
            )

        return retry_call(
            _create,
            max_attempts=self._config.api_retry_attempts,
            should_retry=is_transient_github_error,
        )


def _split_repo(full_name: str) -> tuple[str, str]:
    if "/" not in full_name:
        raise ValueError(f"invalid gitcode_repo: {full_name}")
    owner, repo = full_name.split("/", 1)
    return owner, repo
