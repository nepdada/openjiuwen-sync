"""Merge webhook handler: GitCode branch sync and optional GitHub PR cleanup."""

from __future__ import annotations

import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeHTTPStatusError

from bot0_gitcode_sync.comment_sync.enqueue import enqueue_comment_sync_job_safe
from bot0_gitcode_sync.config import Bot0Config
from bot0_gitcode_sync.git_sync import GitCodeToGitHubSync, GitSyncError, GitSyncTimeoutError
from bot0_gitcode_sync.github_auth import resolve_github_token
from bot0_gitcode_sync.github_client import MERGE_COMMENT_BODY, GitHubSyncClient
from bot0_gitcode_sync.metadata import GitHubMirrorRef, parse_github_mirror_ref
from bot0_gitcode_sync.models.events import BranchPushEvent, MergeEvent
from bot0_gitcode_sync.models import SyncResult
from bot0_gitcode_sync.native_pr_exporter import NativeExportResult, NativePrExporter
from bot0_gitcode_sync.state import StateStore
from bot0_gitcode_sync.state.store import SyncRecord
from bot0_gitcode_sync.state_prune import prune_bot0_state
from shared.logging.console import log
from shared.logging.notify import send_notification
from shared.retry import is_transient_github_error, retry_call


class MergeEventHandler:
    def __init__(self, config: Bot0Config, store: StateStore) -> None:
        self._config = config
        self._store = store
        self._gitcode = GitCode(api_key=config.gitcode_token)
        self._github = GitHubSyncClient(lambda: resolve_github_token(config))

    def close(self) -> None:
        self._gitcode.close()
        self._github.close()

    def __enter__(self) -> "MergeEventHandler":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def handle_event(self, event: MergeEvent | BranchPushEvent) -> SyncResult:
        if isinstance(event, BranchPushEvent):
            return self.handle_branch_push(event)
        return self.handle(event)

    def handle_branch_push(self, event: BranchPushEvent) -> SyncResult:
        started = time.monotonic()
        dedup_key = event.dedup_key

        if self._store.is_processed(dedup_key):
            log(
                "bot0",
                f"duplicate branch push repo={event.gitcode_repo_full} "
                f"branch={event.branch} action={event.action}",
            )
            return SyncResult(
                skipped=True,
                reason="already_processed",
                gitcode_repo=event.gitcode_repo_full,
                target_branch=event.branch,
                merge_commit_sha=event.commit_sha,
                dedup_key=dedup_key,
            )

        github_repo = self._config.resolve_github_repo(event.gitcode_owner, event.gitcode_repo)
        if not github_repo:
            log(
                "bot0",
                f"no github mapping for gitcode repo {event.gitcode_repo_full}; "
                f"skipping branch {event.action}",
            )
            return SyncResult(
                skipped=True,
                reason="no_github_mapping",
                gitcode_repo=event.gitcode_repo_full,
                target_branch=event.branch,
                merge_commit_sha=event.commit_sha,
                dedup_key=dedup_key,
                duration_seconds=time.monotonic() - started,
            )

        target = self._config.resolve_gitcode_target(event.gitcode_owner, event.gitcode_repo)
        if target is None:
            return SyncResult(
                skipped=True,
                reason="unknown_gitcode_repo",
                gitcode_repo=event.gitcode_repo_full,
                target_branch=event.branch,
                merge_commit_sha=event.commit_sha,
                dedup_key=dedup_key,
                duration_seconds=time.monotonic() - started,
            )

        github_push_sha = ""
        if event.action == "create":
            if self._config.skip_git_sync:
                github_push_sha = event.commit_sha
                log("bot0", "BOT0_SKIP_GIT_SYNC=1; skipping branch create push")
            else:
                github_push_sha = self._sync_named_branch(
                    gitcode_owner=event.gitcode_owner,
                    gitcode_repo=event.gitcode_repo,
                    github_repo=github_repo,
                    target=target,
                    branch=event.branch,
                    dedup_key=dedup_key,
                )
        elif event.action == "delete":
            if self._config.skip_git_sync:
                log("bot0", "BOT0_SKIP_GIT_SYNC=1; skipping branch delete")
            else:
                self._delete_github_branch(github_repo, event.branch, dedup_key=dedup_key)
        else:
            return SyncResult(
                skipped=True,
                reason="unknown_branch_action",
                gitcode_repo=event.gitcode_repo_full,
                target_branch=event.branch,
                merge_commit_sha=event.commit_sha,
                dedup_key=dedup_key,
                duration_seconds=time.monotonic() - started,
            )

        duration = time.monotonic() - started
        processed_at = datetime.now(timezone.utc).isoformat()
        self._store.mark_processed(
            dedup_key,
            SyncRecord(
                repo=event.gitcode_repo_full,
                mr_id=0,
                merge_sha=event.commit_sha,
                target_branch=event.branch,
                github_push_sha=github_push_sha,
                github_repo=github_repo,
                github_pr=None,
                processed_at=processed_at,
                duration_seconds=duration,
            ),
        )
        # Allow the opposite action (delete↔create) for the same branch tip.
        self._store.clear_processed(event.opposite_dedup_key())
        log(
            "bot0",
            f"branch {event.action} synced repo={event.gitcode_repo_full} "
            f"branch={event.branch} sha={event.commit_sha[:7]} "
            f"github={github_repo} duration={duration:.2f}s",
        )
        return SyncResult(
            skipped=False,
            reason=f"branch_{event.action}",
            gitcode_repo=event.gitcode_repo_full,
            target_branch=event.branch,
            merge_commit_sha=event.commit_sha,
            github_push_sha=github_push_sha,
            github_repo=github_repo,
            duration_seconds=duration,
            dedup_key=dedup_key,
        )

    def handle(self, event: MergeEvent) -> SyncResult:
        started = time.monotonic()
        dedup_key = event.dedup_key

        if self._store.is_processed(dedup_key):
            existing = self._store.get_record(dedup_key)
            log(
                "bot0",
                f"duplicate merge repo={event.gitcode_repo_full} "
                f"mr={event.merge_request_id} sha={event.merge_commit_sha[:7]}",
            )
            return SyncResult(
                skipped=True,
                reason="already_processed",
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                target_branch=event.target_branch,
                merge_commit_sha=event.merge_commit_sha,
                github_push_sha=existing.github_push_sha if existing else "",
                github_repo=existing.github_repo if existing else "",
                github_pr=existing.github_pr if existing else None,
                dedup_key=dedup_key,
            )

        github_repo = self._config.resolve_github_repo(event.gitcode_owner, event.gitcode_repo)
        if not github_repo:
            log(
                "bot0",
                f"no github mapping for gitcode repo {event.gitcode_repo_full}; skipping sync",
            )
            return SyncResult(
                skipped=True,
                reason="no_github_mapping",
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                target_branch=event.target_branch,
                merge_commit_sha=event.merge_commit_sha,
                dedup_key=dedup_key,
                duration_seconds=time.monotonic() - started,
            )

        target = self._config.resolve_gitcode_target(event.gitcode_owner, event.gitcode_repo)
        if target is None:
            return SyncResult(
                skipped=True,
                reason="unknown_gitcode_repo",
                gitcode_repo=event.gitcode_repo_full,
                merge_request_id=event.merge_request_id,
                target_branch=event.target_branch,
                merge_commit_sha=event.merge_commit_sha,
                dedup_key=dedup_key,
                duration_seconds=time.monotonic() - started,
            )

        mirror_ref = self._load_github_mirror_ref(event)
        github_pr = mirror_ref.github_pr if mirror_ref else None
        export_result: NativeExportResult | None = None

        if (
            not mirror_ref
            and self._config.export_gitcode_native_pr
        ):
            export_result = self._try_export_native_pr(
                event=event,
                github_repo=github_repo,
                target=target,
            )
            if export_result and export_result.github_pr_number:
                github_pr = export_result.github_pr_number

        if (
            mirror_ref
            and self._config.merge_github_pr
            and not self._config.skip_git_sync
        ):
            self._merge_github_pr_if_open(mirror_ref)

        github_push_sha = ""
        if not self._config.skip_git_sync:
            github_push_sha = self._sync_branch(
                event=event,
                github_repo=github_repo,
                target=target,
            )
        else:
            github_push_sha = event.merge_commit_sha
            log("bot0", "BOT0_SKIP_GIT_SYNC=1; skipping git push")

        if mirror_ref:
            self._post_sync_github_actions(mirror_ref)
        elif export_result is not None:
            NativePrExporter(
                self._config,
                self._store,
                gitcode=self._gitcode,
                github=self._github,
            ).post_sync_actions(github_repo, export_result)

        # Bot2 syncs comments for Bot1 mirror MRs; Bot0 only syncs native GitCode MR exports.
        if export_result and export_result.github_pr_number:
            enqueue_comment_sync_job_safe(
                self._store,
                self._config,
                event=event,
                github_repo=github_repo,
                github_pr=export_result.github_pr_number,
            )

        duration = time.monotonic() - started
        processed_at = datetime.now(timezone.utc).isoformat()
        self._store.mark_processed(
            dedup_key,
            SyncRecord(
                repo=event.gitcode_repo_full,
                mr_id=event.merge_request_id,
                merge_sha=event.merge_commit_sha,
                target_branch=event.target_branch,
                github_push_sha=github_push_sha,
                github_repo=github_repo,
                github_pr=github_pr,
                processed_at=processed_at,
                duration_seconds=duration,
            ),
        )
        prune_bot0_state(
            self._store,
            retention_days=self._config.state_prune_retention_days,
        )

        log(
            "bot0",
            f"sync complete repo={event.gitcode_repo_full} mr={event.merge_request_id} "
            f"branch={event.target_branch} merge_sha={event.merge_commit_sha[:7]} "
            f"github_push_sha={github_push_sha[:7]} github_pr={github_pr} "
            f"duration={duration:.2f}s",
        )

        return SyncResult(
            skipped=False,
            reason="synced",
            gitcode_repo=event.gitcode_repo_full,
            merge_request_id=event.merge_request_id,
            target_branch=event.target_branch,
            merge_commit_sha=event.merge_commit_sha,
            github_push_sha=github_push_sha,
            github_repo=github_repo,
            github_pr=github_pr,
            duration_seconds=duration,
            dedup_key=dedup_key,
        )

    def _sync_branch(self, *, event: MergeEvent, github_repo: str, target) -> str:
        return self._sync_named_branch(
            gitcode_owner=event.gitcode_owner,
            gitcode_repo=event.gitcode_repo,
            github_repo=github_repo,
            target=target,
            branch=event.target_branch,
            dedup_key=event.dedup_key,
            merge_request_id=event.merge_request_id,
        )

    def _sync_named_branch(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        github_repo: str,
        target,
        branch: str,
        dedup_key: str,
        merge_request_id: int = 0,
    ) -> str:
        gitcode_repo_full = f"{gitcode_owner}/{gitcode_repo}"
        workdir = self._repo_workdir(gitcode_owner, gitcode_repo)
        syncer = GitCodeToGitHubSync(
            workdir=workdir,
            github_remote_url=self._config.github_remote_url(
                github_repo,
                token=resolve_github_token(self._config),
            ),
            gitcode_remote_url=self._config.gitcode_remote_url(target),
            command_timeout_seconds=self._config.git_command_timeout_seconds,
        )

        def _push() -> str:
            return syncer.sync_branch(branch, force_push=self._config.force_push)

        try:
            return retry_call(
                _push,
                max_attempts=self._config.push_retry_attempts,
                retry_on=(GitSyncError,),
            )
        except GitSyncError as exc:
            timed_out = isinstance(exc, GitSyncTimeoutError) or "timed out" in str(exc).lower()
            kind = "git_timeout" if timed_out else "git_sync_failed"
            mr_part = f" mr={merge_request_id}" if merge_request_id else ""
            log(
                "bot0",
                f"github push failed after retries kind={kind} "
                f"repo={gitcode_repo_full}{mr_part} "
                f"branch={branch} dedup={dedup_key} "
                f"NOT marked processed (webhook already 202; no GitCode redelivery)\n"
                f"{traceback.format_exc()}",
            )
            send_notification(
                (
                    f"Bot0 {kind}: GitCode→GitHub branch sync failed.\n"
                    f"repo={gitcode_repo_full}{mr_part} "
                    f"branch={branch}\n"
                    f"dedup={dedup_key}\n"
                    f"error={exc}\n"
                    f"NOT marked processed; webhook already returned 202 so GitCode "
                    f"will not auto-redeliver. Re-run poll-once or replay the event."
                ),
                subject=f"[Bot0] {kind}",
            )
            raise

    def _delete_github_branch(self, github_repo: str, branch: str, *, dedup_key: str) -> None:
        def _delete() -> bool:
            return self._github.delete_branch(github_repo, branch)

        try:
            retry_call(
                _delete,
                max_attempts=self._config.api_retry_attempts,
                retry_on=(httpx.HTTPStatusError, httpx.RequestError),
            )
        except Exception as exc:
            log(
                "bot0",
                f"github branch delete failed repo={github_repo} branch={branch} "
                f"dedup={dedup_key}\n{traceback.format_exc()}",
            )
            send_notification(
                (
                    f"Bot0 github branch delete failed.\n"
                    f"github_repo={github_repo} branch={branch}\n"
                    f"dedup={dedup_key}\n"
                    f"error={exc}"
                ),
                subject="[Bot0] branch delete failed",
            )
            raise

    def _repo_workdir(self, owner: str, repo: str) -> Path:
        safe = f"{owner}__{repo}".replace("/", "_")
        return self._config.git_workdir / safe

    def _try_export_native_pr(
        self,
        event: MergeEvent,
        *,
        github_repo: str,
        target,
    ) -> NativeExportResult | None:
        exporter = NativePrExporter(
            self._config,
            self._store,
            gitcode=self._gitcode,
            github=self._github,
        )
        try:
            return exporter.export(
                event,
                github_repo=github_repo,
                workdir=self._repo_workdir(event.gitcode_owner, event.gitcode_repo),
                target=target,
            )
        except Exception:
            log(
                "bot0",
                f"WARN: native export unexpected error "
                f"gitcode_repo={event.gitcode_repo_full} gitcode_mr_id={event.merge_request_id}\n"
                f"{traceback.format_exc()}",
            )
            if not self._config.export_native_pr_non_fatal:
                raise
            return None

    def _load_github_mirror_ref(self, event: MergeEvent) -> Optional[GitHubMirrorRef]:
        ref = self._mirror_ref_from_body(event.pr_description, event)
        if ref is not None:
            log("bot0", f"resolved github PR from MR body mr={event.merge_request_id}")
            return ref
        return self._mirror_ref_from_api(event)

    def _mirror_ref_from_body(
        self,
        body: Optional[str],
        event: MergeEvent,
    ) -> Optional[GitHubMirrorRef]:
        ref = parse_github_mirror_ref(body)
        if ref is None:
            return None
        return self._finalize_mirror_ref(ref, event)

    def _finalize_mirror_ref(
        self,
        ref: GitHubMirrorRef,
        event: MergeEvent,
    ) -> GitHubMirrorRef:
        if ref.github_repo:
            # Metadata blocks keep the repo name from when they were written, so
            # after a rename the body still points at the old repo (GitHub 301s).
            canonical = self._config.mirror_map.canonicalize_github(ref.github_repo)
            if canonical == ref.github_repo:
                return ref
            log("bot0", f"meta github_repo {ref.github_repo} -> {canonical}")
            return GitHubMirrorRef(
                github_pr=ref.github_pr,
                github_repo=canonical,
                github_branch=ref.github_branch,
                is_bot4=ref.is_bot4,
            )
        resolved = self._config.resolve_github_repo(event.gitcode_owner, event.gitcode_repo)
        if resolved:
            return GitHubMirrorRef(
                github_pr=ref.github_pr,
                github_repo=resolved,
                github_branch=ref.github_branch,
                is_bot4=ref.is_bot4,
            )
        return ref

    def _mirror_ref_from_api(self, event: MergeEvent) -> Optional[GitHubMirrorRef]:
        lookup_numbers = event.pr_lookup_numbers or (event.merge_request_id,)
        not_found: list[int] = []

        for number in lookup_numbers:
            try:
                pull = self._gitcode.pulls.get(
                    number=number,
                    owner=event.gitcode_owner,
                    repo=event.gitcode_repo,
                )
            except GitCodeHTTPStatusError as exc:
                if exc.status_code == 404:
                    not_found.append(number)
                    continue
                log(
                    "bot0",
                    f"failed to load gitcode PR #{number}\n{traceback.format_exc()}",
                )
                return None
            except Exception:
                log(
                    "bot0",
                    f"failed to load gitcode PR #{number}\n{traceback.format_exc()}",
                )
                return None

            body = getattr(pull, "body", None) or getattr(pull, "description", None)
            ref = self._mirror_ref_from_body(str(body or ""), event)
            if ref is not None:
                log("bot0", f"resolved github PR from API mr=#{number}")
                return ref
            return None

        if not_found:
            log(
                "bot0",
                f"gitcode PR not found for lookup ids {not_found} "
                f"(repo={event.gitcode_repo_full}); skipping github PR actions",
            )
        return None

    def _post_sync_github_actions(self, mirror_ref: GitHubMirrorRef) -> None:
        self._comment_with_retry(mirror_ref)
        if self._config.merge_github_pr:
            self._add_merged_label_with_retry(mirror_ref)
        else:
            self._close_pr_if_open(mirror_ref)
            self._add_merged_label_with_retry(mirror_ref)
        if mirror_ref.is_bot4:
            self._add_bot4_check_successful_label(mirror_ref)
        self._delete_bot4_sync_branch_if_present(mirror_ref)

    def _add_bot4_check_successful_label(self, mirror_ref: GitHubMirrorRef) -> None:
        """Label Bot4 GitHub PRs with check-successful after GitCode merge (best-effort)."""
        label = (self._config.native_pr_mirror_label or "").strip()
        if not label:
            return

        def _add() -> None:
            self._github.add_labels(
                mirror_ref.github_repo,
                mirror_ref.github_pr,
                [label],
            )

        try:
            retry_call(
                _add,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"labeled {label!r} on bot4 github "
                f"{mirror_ref.github_repo}#{mirror_ref.github_pr}",
            )
        except Exception:
            log(
                "bot0",
                f"failed to add label {label!r} on bot4 github "
                f"{mirror_ref.github_repo}#{mirror_ref.github_pr}\n"
                f"{traceback.format_exc()}",
            )

    def _delete_bot4_sync_branch_if_present(self, mirror_ref: GitHubMirrorRef) -> None:
        """Delete Bot4 fork head ``sync/pr-*`` after GitCode merge (best-effort)."""
        branch = (mirror_ref.github_branch or "").strip()
        if not branch:
            return
        fork_repo = self._config.resolve_github_fork_repo(mirror_ref.github_repo)
        if not fork_repo:
            log(
                "bot0",
                f"WARN: skip deleting {branch}: no github fork mapping for "
                f"{mirror_ref.github_repo}",
            )
            return
        if not self._config.github_fork_token:
            log(
                "bot0",
                f"WARN: skip deleting {fork_repo}:{branch}: GITHUB_FORK_TOKEN not configured",
            )
            return

        def _delete() -> bool:
            client = GitHubSyncClient(self._config.github_fork_token)
            try:
                return client.delete_branch(fork_repo, branch)
            finally:
                client.close()

        try:
            retry_call(
                _delete,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"deleted bot4 sync branch {fork_repo}:{branch} "
                f"(github PR {mirror_ref.github_repo}#{mirror_ref.github_pr})",
            )
        except Exception as exc:
            message = (
                f"Bot0 failed to delete bot4 sync branch {fork_repo}:{branch}: {exc}"
            )
            log("bot0", f"WARN: {message}\n{traceback.format_exc()}")
            send_notification(message, subject="[Bot0] Bot4 sync branch delete failed")

    def _merge_github_pr_if_open(self, mirror_ref: GitHubMirrorRef) -> None:
        try:
            if self._github.is_pr_merged(mirror_ref.github_repo, mirror_ref.github_pr):
                log(
                    "bot0",
                    f"github PR {mirror_ref.github_repo}#{mirror_ref.github_pr} already merged",
                )
                return
            if not self._github.is_pr_open(mirror_ref.github_repo, mirror_ref.github_pr):
                log(
                    "bot0",
                    f"github PR {mirror_ref.github_repo}#{mirror_ref.github_pr} not open; skip merge",
                )
                return
        except Exception:
            log(
                "bot0",
                f"unable to read github PR state {mirror_ref.github_repo}#{mirror_ref.github_pr}\n"
                f"{traceback.format_exc()}",
            )
            return

        def _merge() -> str:
            return self._github.merge_pull_request(
                mirror_ref.github_repo,
                mirror_ref.github_pr,
                fallback_merge_method=self._config.github_pr_merge_method,
            )

        try:
            merge_method = retry_call(
                _merge,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"merged github PR {mirror_ref.github_repo}#{mirror_ref.github_pr} "
                f"(method={merge_method})",
            )
        except Exception as exc:
            message = (
                f"Bot0 failed to merge GitHub PR {mirror_ref.github_repo}#{mirror_ref.github_pr}: {exc}"
            )
            log("bot0", f"WARN: {message}\n{traceback.format_exc()}")
            send_notification(message, subject="[Bot0] GitHub PR merge failed")

    def _comment_with_retry(self, mirror_ref: GitHubMirrorRef) -> None:
        def _comment() -> None:
            self._github.create_pr_comment(
                mirror_ref.github_repo,
                mirror_ref.github_pr,
                MERGE_COMMENT_BODY,
            )

        try:
            retry_call(
                _comment,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"commented on github {mirror_ref.github_repo}#{mirror_ref.github_pr}",
            )
        except Exception:
            log(
                "bot0",
                f"comment failed for {mirror_ref.github_repo}#{mirror_ref.github_pr}\n"
                f"{traceback.format_exc()}",
            )

    def _add_merged_label_with_retry(self, mirror_ref: GitHubMirrorRef) -> None:
        label = self._config.merged_label
        if not label:
            return

        def _add() -> None:
            self._github.add_labels(
                mirror_ref.github_repo,
                mirror_ref.github_pr,
                [label],
            )

        try:
            retry_call(
                _add,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"labeled {label!r} on github {mirror_ref.github_repo}#{mirror_ref.github_pr}",
            )
        except Exception:
            log(
                "bot0",
                f"failed to add label {label!r} on "
                f"{mirror_ref.github_repo}#{mirror_ref.github_pr}\n"
                f"{traceback.format_exc()}",
            )

    def _close_pr_if_open(self, mirror_ref: GitHubMirrorRef) -> None:
        try:
            if not self._github.is_pr_open(mirror_ref.github_repo, mirror_ref.github_pr):
                return
        except Exception:
            log(
                "bot0",
                f"unable to read github PR state {mirror_ref.github_repo}#{mirror_ref.github_pr}",
            )
            return

        def _close() -> None:
            self._github.close_pull_request(mirror_ref.github_repo, mirror_ref.github_pr)

        try:
            retry_call(
                _close,
                max_attempts=self._config.api_retry_attempts,
                should_retry=is_transient_github_error,
            )
            log(
                "bot0",
                f"closed github PR {mirror_ref.github_repo}#{mirror_ref.github_pr}",
            )
        except Exception as exc:
            message = (
                f"Bot0 failed to close GitHub PR {mirror_ref.github_repo}#{mirror_ref.github_pr}: {exc}"
            )
            log("bot0", f"WARN: {message}\n{traceback.format_exc()}")
            send_notification(message, subject="[Bot0] GitHub PR close failed")
