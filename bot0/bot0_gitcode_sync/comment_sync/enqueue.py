"""Enqueue background comment sync jobs from the merge handler."""

from __future__ import annotations

import traceback

from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.models.events import MergeEvent
from bot0_gitcode_sync.state.store import (
    COMMENT_SYNC_STATUS_DONE,
    StateStore,
)
from shared.logging.console import log
from shared.utils.sha import normalize_sha


def try_enqueue_comment_sync_job(
    store: StateStore,
    config: Bot0Config,
    *,
    event: MergeEvent,
    github_repo: str,
    github_pr: int,
) -> bool:
    if not config.comment_sync_enabled:
        return False
    if github_pr <= 0:
        return False

    job_key = StateStore.comment_sync_job_key(
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=event.merge_commit_sha,
    )
    existing = store.get_comment_sync_job(job_key)
    if existing is not None and existing.status == COMMENT_SYNC_STATUS_DONE:
        log(
            "bot0",
            f"comment sync job already done job_key={job_key} github={github_repo}#{github_pr}",
        )
        return True

    store.upsert_comment_sync_job(
        job_key=job_key,
        gitcode_repo=event.gitcode_repo_full,
        gitcode_mr=event.merge_request_id,
        merge_sha=normalize_sha(event.merge_commit_sha),
        github_repo=github_repo,
        github_pr=github_pr,
    )
    log(
        "bot0",
        f"comment sync job enqueued job_key={job_key} "
        f"gitcode_mr={event.merge_request_id} github={github_repo}#{github_pr}",
    )
    return True


def enqueue_comment_sync_job_safe(
    store: StateStore,
    config: Bot0Config,
    *,
    event: MergeEvent,
    github_repo: str,
    github_pr: int | None,
) -> None:
    if github_pr is None:
        return
    try:
        try_enqueue_comment_sync_job(
            store,
            config,
            event=event,
            github_repo=github_repo,
            github_pr=github_pr,
        )
    except Exception:
        log(
            "bot0",
            f"WARN: comment sync enqueue failed "
            f"gitcode_repo={event.gitcode_repo_full} gitcode_mr={event.merge_request_id}\n"
            f"{traceback.format_exc()}",
        )
