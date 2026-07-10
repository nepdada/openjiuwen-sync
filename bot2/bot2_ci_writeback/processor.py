"""Orchestrate scan → validate → incremental writeback → deferred cleanup."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from gitcode_api import GitCode

from bot2_ci_writeback.cla_labels import GitCodeClaLabelService
from bot2_ci_writeback.cleanup import MirrorCleanupService
from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.models.ci_state import CIResult, CIStatus, MirrorPRSnapshot, resolve_ci_status
from bot2_ci_writeback.models.writeback import ProcessOutcome, WritebackPayload
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.scanner.review_comment import should_use_github_review_comment
from bot2_ci_writeback.state.store import StateStore, pending_to_payload
from bot2_ci_writeback.validator import HeadShaValidator
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from bot2_ci_writeback.writeback.github_writeback import GitHubWritebackService
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CIResultProcessor:
    def __init__(
        self,
        config: Bot2Config,
        store: StateStore,
        *,
        gitcode_client: Optional[GitCode] = None,
        github_client: Optional[GitHubWritebackClient] = None,
    ) -> None:
        self._config = config
        self._store = store
        self._gitcode = gitcode_client
        self._github = github_client
        self._gitcode_clients: dict[tuple[str, str], GitCode] = {}
        self._gitcode_branch_clients: dict[tuple[str, str], GitCode] = {}
        self._owns_gitcode = gitcode_client is None
        self._owns_github = github_client is None

    def close(self) -> None:
        if self._owns_github and self._github is not None:
            self._github.close()
        if self._owns_gitcode:
            for client in self._gitcode_clients.values():
                client.close()
            for client in self._gitcode_branch_clients.values():
                client.close()
            self._gitcode_clients.clear()
            self._gitcode_branch_clients.clear()
        if self._gitcode is not None:
            self._gitcode.close()

    def __enter__(self) -> "CIResultProcessor":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _get_gitcode(self, target: MirrorTarget) -> GitCode:
        if self._gitcode is not None:
            return self._gitcode
        key = (target.gitcode_owner, target.gitcode_repo)
        if key not in self._gitcode_clients:
            self._gitcode_clients[key] = GitCode(
                api_key=self._config.gitcode_token,
                owner=target.gitcode_owner,
                repo=target.gitcode_repo,
            )
        return self._gitcode_clients[key]

    def _get_gitcode_branch(self, target: MirrorTarget) -> GitCode:
        if not target.uses_external_branch_repo:
            return self._get_gitcode(target)
        if self._gitcode is not None:
            return self._gitcode
        key = (target.branch_repo_owner, target.branch_repo_name)
        if key not in self._gitcode_branch_clients:
            self._gitcode_branch_clients[key] = GitCode(
                api_key=self._config.gitcode_branch_token,
                owner=target.branch_repo_owner,
                repo=target.branch_repo_name,
            )
        return self._gitcode_branch_clients[key]

    def _resolve_target(self, snapshot: MirrorPRSnapshot) -> MirrorTarget:
        if snapshot.gitcode_owner and snapshot.gitcode_repo:
            return MirrorTarget(
                gitcode_owner=snapshot.gitcode_owner,
                gitcode_repo=snapshot.gitcode_repo,
            )
        resolved = self._config.mirror_map.resolve(snapshot.metadata.github_repo)
        if resolved is not None:
            return resolved
        raise ValueError(
            f"no GitCode mirror target for github repo {snapshot.metadata.github_repo!r}"
        )

    def _get_github(self) -> GitHubWritebackClient:
        if self._github is None:
            self._github = GitHubWritebackClient(self._config.github_token)
        return self._github

    def _sync_key(self, snapshot: MirrorPRSnapshot) -> str:
        return StateStore.gitcode_pr_key(
            snapshot.gitcode_owner,
            snapshot.gitcode_repo,
            snapshot.gitcode_pr_number,
        )

    def _is_github_pr_open(self, github_repo: str, github_pr: int) -> bool:
        return self._get_github().is_pr_open(github_repo, github_pr)

    def _get_synced_comment_ids(self, gitcode_owner: str, gitcode_repo: str, gitcode_pr_number: int) -> set[str]:
        key = StateStore.gitcode_pr_key(gitcode_owner, gitcode_repo, gitcode_pr_number)
        return self._store.get_synced_comment_ids(key)

    def _resolve_github_reply_target(
        self,
        sync_key: str,
        parent_gitcode_comment_id: Optional[str],
    ) -> Optional[int]:
        if not parent_gitcode_comment_id:
            return None
        return self._store.get_github_comment_id(sync_key, parent_gitcode_comment_id)

    def _with_reply_target(self, payload: WritebackPayload, sync_key: str) -> WritebackPayload:
        if not payload.parent_gitcode_comment_id:
            return payload
        in_reply_to = self._resolve_github_reply_target(sync_key, payload.parent_gitcode_comment_id)
        if in_reply_to == payload.in_reply_to:
            return payload
        return WritebackPayload(
            github_repo=payload.github_repo,
            github_pr=payload.github_pr,
            head_sha=payload.head_sha,
            status=payload.status,
            comment_body=payload.comment_body,
            labels=payload.labels,
            gitcode_comment_id=payload.gitcode_comment_id,
            parent_gitcode_comment_id=payload.parent_gitcode_comment_id,
            in_reply_to=in_reply_to,
            use_review_comment=payload.use_review_comment,
            review_path=payload.review_path,
            review_line=payload.review_line,
            review_start_line=payload.review_start_line,
            review_commit_sha=payload.review_commit_sha,
            gitcode_author=payload.gitcode_author,
            gitcode_author_id=payload.gitcode_author_id,
            gitcode_created_at=payload.gitcode_created_at,
            check_run=payload.check_run,
            stale=payload.stale,
        )

    def _parent_is_review_comment(
        self,
        sync_key: str,
        parent_gitcode_comment_id: Optional[str],
    ) -> bool:
        if not parent_gitcode_comment_id:
            return False
        return self._store.is_github_review_comment(sync_key, parent_gitcode_comment_id)

    def _build_writeback_payload(
        self,
        *,
        snapshot: MirrorPRSnapshot,
        ci: CIResult,
        sync_key: str,
        stale: bool,
        label_tuple: tuple[str, ...],
    ) -> WritebackPayload:
        parent_is_review = self._parent_is_review_comment(sync_key, ci.parent_gitcode_comment_id)
        in_reply_to = self._resolve_github_reply_target(sync_key, ci.parent_gitcode_comment_id)
        use_review = should_use_github_review_comment(ci, parent_is_review=parent_is_review)
        # Parent stored as issue comment (e.g. review 422 fallback) — reply on conversation.
        if ci.parent_gitcode_comment_id and in_reply_to is not None and not parent_is_review:
            use_review = False
        return WritebackPayload(
            github_repo=snapshot.metadata.github_repo,
            github_pr=snapshot.metadata.github_pr,
            head_sha=snapshot.metadata.head_sha,
            status=ci.status,
            comment_body=ci.comment_body,
            labels=label_tuple,
            gitcode_comment_id=ci.gitcode_comment_id,
            parent_gitcode_comment_id=ci.parent_gitcode_comment_id,
            in_reply_to=in_reply_to,
            use_review_comment=use_review,
            review_path=ci.file_path if use_review else "",
            review_line=ci.line if use_review else 0,
            review_start_line=ci.start_line if use_review else 0,
            review_commit_sha=ci.commit_sha if use_review else "",
            review_side=ci.review_side if use_review else "RIGHT",
            gitcode_author=ci.author,
            gitcode_author_id=ci.author_id,
            gitcode_created_at=ci.created_at,
            check_run=ci.check_run,
            stale=stale,
        )

    def _is_cleaned_up(self, gitcode_owner: str, gitcode_repo: str, gitcode_pr_number: int) -> bool:
        key = StateStore.gitcode_pr_key(gitcode_owner, gitcode_repo, gitcode_pr_number)
        return self._store.is_cleaned_up(key)

    def run_once(self) -> list[ProcessOutcome]:
        outcomes: list[ProcessOutcome] = []
        outcomes.extend(self._drain_pending())

        for target in self._config.mirror_map.unique_gitcode_targets():
            scanner = GitCodeScanner(
                self._get_gitcode(target),
                target,
                bot1_state_file=self._config.bot1_state_file,
                list_tracked_pr_numbers=self._store.list_tracked_gitcode_pr_numbers,
                branch_client=self._get_gitcode_branch(target),
                comment_sync_mode=self._config.comment_sync_mode,
            )

            cla = GitCodeClaLabelService(self._get_gitcode(target), target)
            for pr_number in scanner.list_tracked_open_pr_numbers():
                cla.maybe_flip_cla_label(pr_number)

            for snapshot in scanner.list_active_mirror_prs(
                github_pr_open=self._is_github_pr_open,
                synced_comment_ids=self._get_synced_comment_ids,
            ):
                outcomes.extend(self.process_snapshot(snapshot))

            if self._config.enable_cleanup:
                for snapshot in scanner.list_cleanup_candidates(
                    github_pr_open=self._is_github_pr_open,
                    is_cleaned_up=self._is_cleaned_up,
                ):
                    outcomes.append(self._process_cleanup(snapshot))

        self._store.save()
        return outcomes

    def process_snapshot(self, snapshot: MirrorPRSnapshot) -> list[ProcessOutcome]:
        meta = snapshot.metadata
        sync_key = self._sync_key(snapshot)
        outcomes: list[ProcessOutcome] = []

        for ci in snapshot.ci_results:
            outcomes.append(self._process_ci_result(snapshot, ci, sync_key))

        if not snapshot.ci_results:
            label_outcome = self._maybe_sync_labels(snapshot, sync_key)
            if label_outcome is not None:
                outcomes.append(label_outcome)

        if outcomes:
            return outcomes

        outcome = ProcessOutcome(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            head_sha=meta.head_sha,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            ci_status=CIStatus.UNKNOWN.value,
            skipped=True,
            reason="no_new_ci_comments",
        )
        log(
            "bot2",
            f"skip {meta.github_repo}#{meta.github_pr} "
            f"gitcode_pr={snapshot.gitcode_pr_number} — no new CI comments or labels to sync",
        )
        return [outcome]

    def _maybe_sync_labels(
        self,
        snapshot: MirrorPRSnapshot,
        sync_key: str,
    ) -> Optional[ProcessOutcome]:
        meta = snapshot.metadata
        status = resolve_ci_status(labels=snapshot.labels)
        if not status.is_terminal:
            return None

        label_tuple = tuple(
            label for label in snapshot.labels if label in {"ci-successful", "ci-failed", "ci-running"}
        ) or (status.value,)
        if label_tuple == self._store.get_last_synced_labels(sync_key):
            return None

        validation = HeadShaValidator(self._get_github()).validate(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            mirror_head_sha=meta.head_sha,
        )
        payload = WritebackPayload(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            head_sha=meta.head_sha,
            status=status,
            comment_body="",
            labels=label_tuple,
            stale=validation.stale,
        )
        outcome = ProcessOutcome(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            head_sha=meta.head_sha,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            ci_status=status.value,
            stale=validation.stale,
            reason="label_sync",
        )
        if validation.stale:
            return outcome

        svc = GitHubWritebackService(
            self._get_github(),
            enable_check_run=False,
            retry_attempts=self._config.writeback_retry_attempts,
        )
        try:
            svc.sync_labels(payload, stale=False)
        except Exception as exc:
            outcome.error = str(exc)
            outcome.writeback_ok = False
            return outcome

        self._store.mark_labels_synced(sync_key, label_tuple)
        outcome.writeback_ok = True
        log(
            "bot2",
            f"label sync ok {meta.github_repo}#{meta.github_pr} "
            f"gitcode_pr={snapshot.gitcode_pr_number} labels={list(label_tuple)}",
        )
        return outcome

    def _process_ci_result(
        self,
        snapshot: MirrorPRSnapshot,
        ci: CIResult,
        sync_key: str,
    ) -> ProcessOutcome:
        meta = snapshot.metadata
        base = ProcessOutcome(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            head_sha=meta.head_sha,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            ci_status=ci.status.value if ci else CIStatus.UNKNOWN.value,
            gitcode_comment_id=ci.gitcode_comment_id,
        )

        if not ci.comment_body.strip():
            base.skipped = True
            base.reason = "empty_ci_comment"
            return base

        if (
            ci.gitcode_comment_id
            and ci.gitcode_comment_id in self._store.get_synced_comment_ids(sync_key)
        ):
            base.skipped = True
            base.reason = "already_synced"
            log(
                "bot2",
                f"skip {meta.github_repo}#{meta.github_pr} "
                f"gc_comment={ci.gitcode_comment_id} — already synced",
            )
            return base

        if not ci.is_openlibing_ci and not ci.force_sync:
            if ci.status == CIStatus.UNKNOWN:
                base.skipped = True
                base.reason = "no_ci_status"
                log(
                    "bot2",
                    f"skip {meta.github_repo}#{meta.github_pr} "
                    f"gc_comment={ci.gitcode_comment_id} — CI comment found but no ci-* label",
                )
                return base

            if not ci.status.is_terminal:
                base.skipped = True
                base.reason = "ci_not_terminal"
                log(
                    "bot2",
                    f"skip {meta.github_repo}#{meta.github_pr} "
                    f"gc_comment={ci.gitcode_comment_id} — CI still {ci.status.value}",
                )
                return base

        validation = HeadShaValidator(self._get_github()).validate(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            mirror_head_sha=meta.head_sha,
        )
        if validation.stale:
            base.stale = True
            base.reason = validation.reason

        if ci.status == CIStatus.UNKNOWN:
            label_tuple = ci.labels
        else:
            label_tuple = ci.labels or (ci.status.value,)

        payload = self._build_writeback_payload(
            snapshot=snapshot,
            ci=ci,
            sync_key=sync_key,
            stale=validation.stale,
            label_tuple=label_tuple,
        )

        if ci.parent_gitcode_comment_id and payload.in_reply_to is None:
            base.skipped = True
            base.reason = "parent_not_synced"
            log(
                "bot2",
                f"skip reply {meta.github_repo}#{meta.github_pr} "
                f"gc_comment={ci.gitcode_comment_id} parent={ci.parent_gitcode_comment_id} "
                f"— waiting for parent GitHub comment mapping",
            )
            return base

        return self._execute_writeback(
            self._with_reply_target(payload, sync_key),
            base,
            sync_key=sync_key,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            source_branch=snapshot.source_branch,
            target=self._resolve_target(snapshot),
        )

    def _drain_pending(self) -> list[ProcessOutcome]:
        outcomes: list[ProcessOutcome] = []
        writeback = GitHubWritebackService(
            self._get_github(),
            enable_check_run=self._config.enable_check_run,
            retry_attempts=self._config.writeback_retry_attempts,
        )
        validator = HeadShaValidator(self._get_github())

        for item in self._store.list_pending():
            payload = pending_to_payload(item)
            target = self._config.mirror_map.resolve(payload.github_repo)
            sync_key = StateStore.gitcode_pr_key(
                target.gitcode_owner if target else "",
                target.gitcode_repo if target else "",
                item.gitcode_pr_number,
            )
            base = ProcessOutcome(
                github_repo=payload.github_repo,
                github_pr=payload.github_pr,
                head_sha=payload.head_sha,
                gitcode_pr_number=item.gitcode_pr_number,
                ci_status=payload.status.value,
                gitcode_comment_id=payload.gitcode_comment_id,
                reason="pending_retry",
            )
            validation = validator.validate(
                github_repo=payload.github_repo,
                github_pr=payload.github_pr,
                mirror_head_sha=payload.head_sha,
            )
            if validation.stale:
                base.stale = True
                base.reason = validation.reason
                payload = WritebackPayload(
                    github_repo=payload.github_repo,
                    github_pr=payload.github_pr,
                    head_sha=payload.head_sha,
                    status=payload.status,
                    comment_body=payload.comment_body,
                    labels=payload.labels,
                    gitcode_comment_id=payload.gitcode_comment_id,
                    parent_gitcode_comment_id=payload.parent_gitcode_comment_id,
                    in_reply_to=payload.in_reply_to,
                    use_review_comment=payload.use_review_comment,
                    review_path=payload.review_path,
                    review_line=payload.review_line,
                    review_start_line=payload.review_start_line,
                    review_commit_sha=payload.review_commit_sha,
                    check_run=payload.check_run,
                    stale=True,
                )

            payload = self._with_reply_target(payload, sync_key)

            if self._store.is_duplicate(payload):
                self._store.remove_pending(payload)
                if payload.gitcode_comment_id:
                    self._store.mark_comment_synced(sync_key, payload.gitcode_comment_id)
                base.duplicate = True
                base.skipped = True
                base.reason = "pending_already_written"
                outcomes.append(base)
                continue

            outcome = self._execute_writeback(
                payload,
                base,
                sync_key=sync_key,
                gitcode_pr_number=item.gitcode_pr_number,
                source_branch=item.source_branch,
                writeback=writeback,
                target=self._config.mirror_map.resolve(payload.github_repo),
            )
            if not outcome.writeback_ok and outcome.error:
                item.attempts += 1
                item.last_error = outcome.error
            outcomes.append(outcome)
        return outcomes

    def _execute_writeback(
        self,
        payload: WritebackPayload,
        base: ProcessOutcome,
        *,
        sync_key: str,
        gitcode_pr_number: int,
        source_branch: str,
        writeback: Optional[GitHubWritebackService] = None,
        target: Optional[MirrorTarget] = None,
    ) -> ProcessOutcome:
        if self._store.is_duplicate(payload):
            base.duplicate = True
            base.skipped = True
            base.reason = "already_written"
            if payload.gitcode_comment_id:
                self._store.mark_comment_synced(sync_key, payload.gitcode_comment_id)
            log(
                "bot2",
                f"dedup skip {payload.github_repo}#{payload.github_pr} "
                f"head_sha={payload.head_sha} gc_comment={payload.gitcode_comment_id}",
            )
            return base

        svc = writeback or GitHubWritebackService(
            self._get_github(),
            enable_check_run=self._config.enable_check_run,
            retry_attempts=self._config.writeback_retry_attempts,
        )
        try:
            result = svc.writeback(payload)
        except Exception as exc:
            base.error = str(exc)
            base.writeback_ok = False
            self._store.enqueue_pending(
                payload,
                gitcode_pr_number=gitcode_pr_number,
                source_branch=source_branch,
                created_at=_utc_now(),
                error=str(exc),
            )
            log(
                "bot2",
                f"writeback failed {payload.github_repo}#{payload.github_pr} "
                f"head_sha={payload.head_sha} stale={payload.stale} "
                f"gc_comment={payload.gitcode_comment_id} — queued for retry: {exc}",
            )
            return base

        self._store.mark_written(payload, written_at=_utc_now())
        if payload.gitcode_comment_id:
            self._store.mark_comment_synced(sync_key, payload.gitcode_comment_id)
            if result.comment_id is not None:
                self._store.mark_github_comment_id(
                    sync_key,
                    payload.gitcode_comment_id,
                    int(result.comment_id),
                    kind=result.comment_kind,
                )
        if payload.status.is_terminal and not payload.stale:
            terminal = tuple(
                label
                for label in payload.labels
                if label in {"ci-successful", "ci-failed", "ci-running"}
            ) or (payload.status.value,)
            self._store.mark_labels_synced(sync_key, terminal)
        self._store.remove_pending(payload)
        base.writeback_ok = True
        base.skipped = False
        if not base.reason:
            base.reason = "stale_writeback" if payload.stale else "writeback"
        return base

    def _process_cleanup(self, snapshot: MirrorPRSnapshot) -> ProcessOutcome:
        meta = snapshot.metadata
        sync_key = self._sync_key(snapshot)
        reason = "gitcode_merged" if snapshot.is_merged else "github_pr_closed"
        base = ProcessOutcome(
            github_repo=meta.github_repo,
            github_pr=meta.github_pr,
            head_sha=meta.head_sha,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            ci_status=CIStatus.UNKNOWN.value,
            reason=reason,
        )

        if self._store.is_cleaned_up(sync_key):
            base.skipped = True
            base.reason = "already_cleaned_up"
            return base

        if not self._config.enable_cleanup:
            base.skipped = True
            base.reason = "cleanup_disabled"
            return base

        target = self._resolve_target(snapshot)
        cleanup = MirrorCleanupService(
            self._get_gitcode(target),
            target,
            branch_client=self._get_gitcode_branch(target),
        )
        try:
            base.cleaned_up = cleanup.cleanup(
                gitcode_pr_number=snapshot.gitcode_pr_number,
                github_pr=meta.github_pr,
                source_branch=snapshot.source_branch,
                close_pr=snapshot.is_gitcode_open and not snapshot.is_merged,
            )
        except Exception as exc:
            base.error = str(exc)
            base.writeback_ok = False
            log(
                "bot2",
                f"cleanup failed {meta.github_repo}#{meta.github_pr} "
                f"gitcode_pr={snapshot.gitcode_pr_number} reason={reason}: {exc}",
            )
            return base

        if base.cleaned_up:
            self._store.mark_cleaned_up(sync_key, cleaned_up_at=_utc_now())
            log(
                "bot2",
                f"deferred cleanup {meta.github_repo}#{meta.github_pr} "
                f"gitcode_pr={snapshot.gitcode_pr_number} reason={reason}",
            )
        return base
