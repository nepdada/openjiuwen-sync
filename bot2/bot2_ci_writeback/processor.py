"""Orchestrate scan → validate → incremental writeback → deferred cleanup."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from typing import Iterator, Optional

from gitcode_api import GitCode

from bot2_ci_writeback.bot1_registry import find_gitcode_pr_for_github
from bot2_ci_writeback import bot4_registry
from bot2_ci_writeback.cla_labels import GitCodeClaLabelService
from bot2_ci_writeback.cleanup import MirrorCleanupService
from bot2_ci_writeback.config import Bot2Config
from bot2_ci_writeback.metadata import parse_bot4_sync_meta
from bot2_ci_writeback.models.ci_state import (
    CIResult,
    CIStatus,
    MirrorPRSnapshot,
    resolve_ci_status,
    status_from_label,
)
from bot2_ci_writeback.models.writeback import ProcessOutcome, WritebackPayload
from bot2_ci_writeback.pr_locks import PerPrLocks
from bot2_ci_writeback.scanner.gitcode_scanner import GitCodeScanner
from bot2_ci_writeback.scanner.mirror_filter import (
    LABEL_SYNC_EXCLUDED,
    label_syncable,
)
from bot2_ci_writeback.scanner.review_comment import should_use_github_review_comment
from bot2_ci_writeback.state.store import PendingWriteback, StateStore, pending_to_payload
from bot2_ci_writeback.validator import HeadShaValidator
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from bot2_ci_writeback.writeback.github_writeback import GitHubWritebackService
from bot2_ci_writeback.writeback.gitcode_discussion_reply import (
    make_discussion_reply_poster,
)
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from bot2_ci_writeback.writeback.github_comment_format import truncate_summary
from bot2_ci_writeback.sync.issue_links import (
    Bot1PrIndex,
    Bot3IssueIndex,
    Bot4MetaPrResolver,
    Bot4PrIndex,
)
from bot2_ci_writeback.sync.reverse import ReverseCommentSync
from shared.config.mirror_map import MirrorTarget
from shared.github_app import GitHubAppAuth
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
        pr_locks: Optional[PerPrLocks] = None,
    ) -> None:
        self._config = config
        self._store = store
        self._gitcode = gitcode_client
        self._github = github_client
        self._pr_locks = pr_locks
        self._github_app_auth: Optional[GitHubAppAuth] = None
        self._gitcode_clients: dict[tuple[str, str], GitCode] = {}
        self._gitcode_branch_clients: dict[tuple[str, str], GitCode] = {}
        self._gitcode_ci_pipeline_clients: dict[tuple[str, str], GitCode] = {}
        self._owns_gitcode = gitcode_client is None
        self._owns_github = github_client is None
        self._issue_index = Bot3IssueIndex(config.bot3_state_file)
        self._pr_index = Bot1PrIndex(config.bot1_state_file)
        self._bot4_pr_index = Bot4PrIndex(config.bot4_state_file)
        self._bot4_meta_resolver = Bot4MetaPrResolver(
            fetch_github_pr_body=self._fetch_github_pr_body,
            fetch_gitcode_pr_body=self._fetch_gitcode_pr_body,
        )

    @contextmanager
    def _hold_pr(self, sync_key: str) -> Iterator[None]:
        """Serialize dual-lane work for one GitCode MR when locks are configured."""
        if self._pr_locks is None:
            with nullcontext():
                yield
            return
        with self._pr_locks.hold(sync_key):
            yield

    def close(self) -> None:
        if self._owns_github and self._github is not None:
            self._github.close()
        if self._github_app_auth is not None:
            self._github_app_auth.close()
            self._github_app_auth = None
        if self._owns_gitcode:
            for client in self._gitcode_clients.values():
                client.close()
            for client in self._gitcode_branch_clients.values():
                client.close()
            self._gitcode_clients.clear()
            self._gitcode_branch_clients.clear()
        for client in self._gitcode_ci_pipeline_clients.values():
            client.close()
        self._gitcode_ci_pipeline_clients.clear()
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

    def _get_gitcode_ci_pipeline(self, target: MirrorTarget) -> Optional[GitCode]:
        token = (self._config.ci_pipeline_token or "").strip()
        if not token:
            return None
        key = (target.gitcode_owner, target.gitcode_repo)
        if key not in self._gitcode_ci_pipeline_clients:
            self._gitcode_ci_pipeline_clients[key] = GitCode(
                api_key=token,
                owner=target.gitcode_owner,
                repo=target.gitcode_repo,
            )
        return self._gitcode_ci_pipeline_clients[key]

    def _gitcode_writeback_for(self, target: MirrorTarget, *, github_repo: str = "") -> GitCodeWritebackService:
        gitcode = self._get_gitcode(target)
        return GitCodeWritebackService(
            gitcode,
            reply_poster=make_discussion_reply_poster(
                gitcode,
                max_discussion_pages=(
                    1 if self._config.max_comments_per_pr > 0 else 0
                ),
            ),
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
            github_repo=github_repo,
            ci_pipeline_client=self._get_gitcode_ci_pipeline(target),
        )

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
            mapped = self._config.mirror_map.resolve_gitcode_target(
                snapshot.gitcode_owner, snapshot.gitcode_repo
            )
            if mapped is not None:
                return mapped
        resolved = self._config.mirror_map.resolve(snapshot.metadata.github_repo)
        if resolved is not None:
            return resolved
        if snapshot.gitcode_owner and snapshot.gitcode_repo:
            return MirrorTarget(
                gitcode_owner=snapshot.gitcode_owner,
                gitcode_repo=snapshot.gitcode_repo,
            )
        raise ValueError(
            f"no GitCode mirror target for github repo {snapshot.metadata.github_repo!r}"
        )

    def _scanner_for(self, target: MirrorTarget) -> GitCodeScanner:
        def _mark(key: str, reason: str) -> None:
            from datetime import datetime, timezone

            self._store.mark_inactive_skip(
                key,
                reason=reason,
                skipped_at=datetime.now(timezone.utc).isoformat(),
            )

        return GitCodeScanner(
            self._get_gitcode(target),
            target,
            bot1_state_file=self._config.bot1_state_file,
            bot4_state_file=self._config.bot4_state_file,
            list_tracked_pr_numbers=self._store.list_tracked_gitcode_pr_numbers,
            branch_client=self._get_gitcode_branch(target),
            comment_sync_mode=self._config.comment_sync_mode,
            max_comments_per_pr=self._config.max_comments_per_pr,
            is_inactive_skip=self._store.is_inactive_skip,
            mark_inactive_skip=_mark,
            mirror_map=self._config.mirror_map,
        )

    def _get_github(self) -> GitHubWritebackClient:
        if self._github is None:
            if self._config.github_app is not None:
                self._github_app_auth = GitHubAppAuth(self._config.github_app)
                log(
                    "bot2",
                    f"github auth=app app_id={self._config.github_app.app_id} "
                    f"installation_id={self._config.github_app.installation_id or '(resolve)'} "
                    f"account={self._config.github_app.account_login or '-'}",
                )
                self._github = GitHubWritebackClient(self._github_app_auth.get_token)
            else:
                self._github = GitHubWritebackClient(self._config.github_token)
        return self._github

    def _fetch_github_pr_body(self, github_repo: str, github_pr: int) -> Optional[str]:
        owner, repo = GitHubWritebackClient.split_repo(github_repo)
        data = self._get_github().get_pull_request(owner, repo, github_pr)
        return str(data.get("body") or "")

    def _fetch_gitcode_pr_body(self, gitcode_repo: str, gitcode_pr: int) -> Optional[str]:
        from bot2_ci_writeback.scanner.mirror_filter import pull_body

        text = (gitcode_repo or "").strip()
        if "/" not in text:
            return None
        owner, repo = text.split("/", 1)
        owner, repo = owner.strip(), repo.strip()
        if not owner or not repo:
            return None
        target = self._config.mirror_map.resolve_gitcode_target(owner, repo)
        if target is None:
            target = MirrorTarget(gitcode_owner=owner, gitcode_repo=repo)
        pull = self._get_gitcode(target).pulls.get(
            number=int(gitcode_pr), owner=owner, repo=repo
        )
        return pull_body(pull)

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
        # Bidirectional: forward map (GC→GH) and reverse map (GH→GC).
        return self._store.find_github_id_for_gitcode_comment(
            sync_key, parent_gitcode_comment_id
        )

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

    def _skip_terminal_pr(
        self,
        sync_key: str,
        *,
        context: str,
        skip_inactive: bool = True,
    ) -> bool:
        """Skip work for terminal PRs.

        ``cleaned_up`` always skips (comment maps are compacted).
        ``inactive_skip`` skips full targeted sync by default, but comment
        edit/delete mutations pass ``skip_inactive=False`` so late events can
        still use retained id maps.
        """
        if self._store.is_cleaned_up(sync_key):
            log("bot2", f"{context}: cleaned_up, skip")
            return True
        if skip_inactive and self._store.is_inactive_skip(sync_key):
            reason = self._store.inactive_skip_reason(sync_key) or "terminal"
            log("bot2", f"{context}: inactive_skip ({reason}), skip")
            return True
        return False

    def run_once(self) -> list[ProcessOutcome]:
        outcomes: list[ProcessOutcome] = []
        outcomes.extend(self._drain_pending())

        for target in self._config.mirror_map.unique_gitcode_targets():
            scanner = self._scanner_for(target)

            cla = GitCodeClaLabelService(self._get_gitcode(target), target)
            for pr_number in scanner.list_cla_flip_pr_numbers():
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

        self._prune_stale_state()
        self._store.save()
        return outcomes

    def _prune_stale_state(self) -> None:
        days = int(self._config.state_prune_retention_days)
        if days <= 0:
            return
        try:
            stats = self._store.prune_stale_state(retention_days=days)
        except Exception as exc:  # noqa: BLE001
            log("bot2", f"state prune failed: {exc}")
            return
        if stats.any_changed:
            log(
                "bot2",
                "state prune "
                f"compacted_cleaned={stats.compacted_syncs} "
                f"retention_days={days}",
            )

    def run_for_github_pr(self, github_repo: str, github_pr: int) -> list[ProcessOutcome]:
        """Process only the mirror PR paired with this GitHub PR (webhook path)."""
        target = self._config.mirror_map.resolve(github_repo)
        if target is None:
            log(
                "bot2",
                f"webhook github {github_repo}#{github_pr}: unmapped repo, skip",
            )
            return []
        gitcode_pr = self._lookup_gitcode_pr_for_github(target, github_repo, github_pr)
        if gitcode_pr is None:
            log(
                "bot2",
                f"webhook github {github_repo}#{github_pr}: no bot1 mirror mapping, skip",
            )
            return []
        return self._process_one_gitcode_pr(target, gitcode_pr)

    def run_for_gitcode_pr(
        self,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
    ) -> list[ProcessOutcome]:
        """Process a single GitCode MR when the webhook names that MR."""
        target = self._config.mirror_map.resolve_gitcode_target(gitcode_owner, gitcode_repo)
        if target is None:
            log(
                "bot2",
                f"webhook gitcode {gitcode_owner}/{gitcode_repo}!{gitcode_pr}: "
                f"not in BOT_MIRROR_MAP, skip",
            )
            return []
        return self._process_one_gitcode_pr(target, gitcode_pr)

    def _lookup_gitcode_pr_for_github(
        self,
        target: MirrorTarget,
        github_repo: str,
        github_pr: int,
    ) -> Optional[int]:
        path = self._config.bot1_state_file
        if path is not None:
            found = find_gitcode_pr_for_github(
                path,
                github_repo=github_repo,
                github_pr=github_pr,
                preferred_target=target,
                mirror_map=self._config.mirror_map,
            )
            if found is not None:
                owner, repo, number = found
                if self._config.mirror_map.same_gitcode(
                    f"{owner}/{repo}", target.full_name
                ):
                    return number

        bot4_path = self._config.bot4_state_file
        if bot4_path is not None:
            found = bot4_registry.find_gitcode_pr_for_github(
                bot4_path,
                github_repo=github_repo,
                github_pr=github_pr,
                preferred_target=target,
                mirror_map=self._config.mirror_map,
            )
            if found is not None:
                owner, repo, number = found
                if self._config.mirror_map.same_gitcode(
                    f"{owner}/{repo}", target.full_name
                ):
                    return number

        bot4_mr = self._lookup_gitcode_pr_via_bot4_meta(
            target, github_repo=github_repo, github_pr=github_pr
        )
        if bot4_mr is not None:
            return bot4_mr

        # Deterministic branch-name probe: Bot1 names mirror branches
        # ``github-pr-{N}`` after the GitHub PR, so the GitCode MR number is
        # the GitHub PR number. One cheap GET validates existence (and that
        # the head branch actually matches) without scanning the registry.
        # This also covers registry write races right after Bot1 mirrors.
        probed = self._lookup_gitcode_pr_via_branch_name(
            target, github_pr, github_repo=github_repo
        )
        if probed is not None:
            return probed

        # Fallback: inspect tracked open MRs on this mirror target only.
        scanner = self._scanner_for(target)
        for pr_number in scanner.list_tracked_open_pr_numbers():
            snapshot = scanner.scan_pr(pr_number)
            if snapshot is None:
                continue
            if (
                self._config.mirror_map.same_github(
                    snapshot.metadata.github_repo, github_repo
                )
                and snapshot.metadata.github_pr == github_pr
            ):
                return pr_number
        return None

    def _lookup_gitcode_pr_via_branch_name(
        self,
        target: MirrorTarget,
        github_pr: int,
        *,
        github_repo: str,
    ) -> Optional[int]:
        """Probe ``github-pr-{N}`` directly: Bot1's deterministic branch name."""
        scanner = self._scanner_for(target)
        snapshot = scanner.scan_pr(github_pr)
        if snapshot is None:
            return None
        # The GitCode MR number only equals the GitHub PR number when its head
        # branch is genuinely the mirror branch for this PR (Bot1 creates one
        # branch per GitHub PR). Repos with pre-existing MR numbers (renames,
        # manual mirrors) diverge — verify instead of assuming.
        if snapshot.source_branch != f"github-pr-{github_pr}":
            return None
        if snapshot.metadata.github_pr != github_pr:
            return None
        if not self._config.mirror_map.same_github(
            snapshot.metadata.github_repo, github_repo
        ):
            # Metadata repo is canonicalized by the scanner; a different repo
            # means the MR belongs to another GitHub PR — do not guess.
            return None
        log(
            "bot2",
            f"resolved gitcode MR via branch name probe: "
            f"{target.gitcode_owner}/{target.gitcode_repo}!{github_pr} "
            f"(github_pr={github_pr})",
        )
        return github_pr

    def _lookup_gitcode_pr_via_bot4_meta(
        self,
        target: MirrorTarget,
        *,
        github_repo: str,
        github_pr: int,
    ) -> Optional[int]:
        """Resolve GitCode MR from Bot4 metadata on the GitHub PR body."""
        try:
            owner, repo = github_repo.split("/", 1)
            pr = self._get_github().get_pull_request(owner, repo, github_pr)
        except Exception as exc:  # noqa: BLE001
            log(
                "bot2",
                f"bot4 meta lookup failed for {github_repo}#{github_pr}: {exc}",
            )
            return None
        body = str(pr.get("body") or "")
        meta = parse_bot4_sync_meta(body)
        if meta is None:
            return None
        if not self._config.mirror_map.same_github(meta.github_repo, github_repo):
            return None
        if meta.github_pr != github_pr:
            return None
        if not self._config.mirror_map.same_gitcode(meta.gitcode_repo, target.full_name):
            return None
        return meta.gitcode_mr

    def _process_one_gitcode_pr(
        self,
        target: MirrorTarget,
        gitcode_pr: int,
    ) -> list[ProcessOutcome]:
        sync_key = StateStore.gitcode_pr_key(
            target.gitcode_owner, target.gitcode_repo, gitcode_pr
        )
        with self._hold_pr(sync_key):
            return self._process_one_gitcode_pr_locked(target, gitcode_pr, sync_key)

    def _process_one_gitcode_pr_locked(
        self,
        target: MirrorTarget,
        gitcode_pr: int,
        sync_key: str,
    ) -> list[ProcessOutcome]:
        context = (
            f"targeted {target.gitcode_owner}/{target.gitcode_repo}!{gitcode_pr}"
        )
        outcomes: list[ProcessOutcome] = []
        # Pending writebacks and CLA mutations belong to the legacy
        # GitCode -> GitHub path. They are intentionally dormant in one-way
        # Jenkins mode.
        if self._config.enable_gitcode_to_github_sync:
            outcomes.extend(self._drain_pending(only_sync_key=sync_key))
        if self._skip_terminal_pr(sync_key, context=context):
            if outcomes:
                self._store.save()
            return outcomes

        scanner = self._scanner_for(target)
        if self._config.enable_gitcode_to_github_sync:
            cla = GitCodeClaLabelService(self._get_gitcode(target), target)
            cla.maybe_flip_cla_label(gitcode_pr)

        synced = self._get_synced_comment_ids(
            target.gitcode_owner, target.gitcode_repo, gitcode_pr
        )
        snapshot = scanner.scan_pr_for_probe(
            gitcode_pr,
            synced_comment_ids=synced,
            github_pr_open=self._is_github_pr_open,
        )
        if snapshot is None:
            log(
                "bot2",
                f"{context}: not a bot1 mirror MR or not found",
            )
            self._store.save()
            return outcomes

        log(
            "bot2",
            f"targeted process {target.gitcode_owner}/{target.gitcode_repo}!"
            f"{gitcode_pr} github={snapshot.metadata.github_repo}#"
            f"{snapshot.metadata.github_pr}",
        )
        outcomes.extend(self.process_snapshot(snapshot))
        self._store.save()
        return outcomes

    def run_github_comment_mutation(
        self,
        *,
        github_repo: str,
        github_pr: int,
        action: str,
        github_comment_id: int,
        body: str = "",
        author: str = "",
        is_review_comment: bool = False,
    ) -> list[ProcessOutcome]:
        if not self._config.enable_github_comment_sync:
            return []
        target = self._config.mirror_map.resolve(github_repo)
        if target is None:
            return []
        gitcode_pr = self._lookup_gitcode_pr_for_github(target, github_repo, github_pr)
        if gitcode_pr is None:
            log(
                "bot2",
                f"github {action} {github_repo}#{github_pr} comment={github_comment_id}: "
                f"no mirror mapping",
            )
            return []
        sync_key = StateStore.gitcode_pr_key(
            target.gitcode_owner, target.gitcode_repo, gitcode_pr
        )
        with self._hold_pr(sync_key):
            if self._skip_terminal_pr(
                sync_key,
                context=(
                    f"github {action} {github_repo}#{github_pr} "
                    f"comment={github_comment_id}"
                ),
                skip_inactive=False,
            ):
                return []
            return self._run_github_comment_mutation_locked(
                target=target,
                github_repo=github_repo,
                github_pr=github_pr,
                gitcode_pr=gitcode_pr,
                sync_key=sync_key,
                action=action,
                github_comment_id=github_comment_id,
                body=body,
                author=author,
                is_review_comment=is_review_comment,  # reserved for review-path edits
            )

    def _run_github_comment_mutation_locked(
        self,
        *,
        target: MirrorTarget,
        github_repo: str,
        github_pr: int,
        gitcode_pr: int,
        sync_key: str,
        action: str,
        github_comment_id: int,
        body: str,
        author: str,
        is_review_comment: bool,
    ) -> list[ProcessOutcome]:
        _ = is_review_comment
        from bot2_ci_writeback.sync.edit_delete import CommentEditDeleteSync

        gitcode = self._get_gitcode(target)
        sync = CommentEditDeleteSync(
            self._store,
            github=self._get_github(),
            gitcode_writeback=GitCodeWritebackService(
                gitcode,
                reply_poster=make_discussion_reply_poster(
                    gitcode,
                    max_discussion_pages=(
                        1 if self._config.max_comments_per_pr > 0 else 0
                    ),
                ),
                issue_index=self._issue_index,
                pr_index=self._pr_index,
                bot4_pr_index=self._bot4_pr_index,
                bot4_meta_resolver=self._bot4_meta_resolver,
                github_repo=github_repo,
            ),
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )
        if action == "deleted":
            result = sync.apply_github_delete_to_gitcode(
                sync_key=sync_key,
                gitcode_owner=target.gitcode_owner,
                gitcode_repo=target.gitcode_repo,
                gitcode_pr=gitcode_pr,
                github_comment_id=github_comment_id,
            )
        else:
            result = sync.apply_github_edit_to_gitcode(
                sync_key=sync_key,
                gitcode_owner=target.gitcode_owner,
                gitcode_repo=target.gitcode_repo,
                gitcode_pr=gitcode_pr,
                github_comment_id=github_comment_id,
                author=author,
                body=body,
                github_repo=github_repo,
            )
        self._store.save()
        return [
            ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha="",
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                writeback_ok=result.ok and not result.skipped,
                skipped=result.skipped,
                reason=f"github_{action}:{result.reason or ('ok' if result.ok else 'fail')}",
            )
        ]

    def run_github_review_thread_resolve(
        self,
        *,
        github_repo: str,
        github_pr: int,
        github_comment_id: int,
        resolved: bool,
        thread_id: str = "",
    ) -> list[ProcessOutcome]:
        """GitHub review-thread resolve/unresolve → GitCode discussion."""
        if not self._config.enable_github_comment_sync:
            return []
        target = self._config.mirror_map.resolve(github_repo)
        if target is None:
            return []
        gitcode_pr = self._lookup_gitcode_pr_for_github(target, github_repo, github_pr)
        if gitcode_pr is None:
            log(
                "bot2",
                f"github review_thread {github_repo}#{github_pr} "
                f"comment={github_comment_id}: no mirror mapping",
            )
            return []
        sync_key = StateStore.gitcode_pr_key(
            target.gitcode_owner, target.gitcode_repo, gitcode_pr
        )
        with self._hold_pr(sync_key):
            if self._skip_terminal_pr(
                sync_key,
                context=(
                    f"github review_thread {github_repo}#{github_pr} "
                    f"comment={github_comment_id}"
                ),
                skip_inactive=False,
            ):
                return []
            from bot2_ci_writeback.sync.resolve import DiscussionResolveSync

            gitcode = self._get_gitcode(target)
            sync = DiscussionResolveSync(
                self._store,
                self._get_github(),
                gitcode,
                max_discussion_pages=(
                    1 if self._config.max_comments_per_pr > 0 else 0
                ),
            )
            outcome = sync.apply_github_resolve_to_gitcode(
                sync_key=sync_key,
                gitcode_owner=target.gitcode_owner,
                gitcode_repo=target.gitcode_repo,
                gitcode_pr=gitcode_pr,
                github_repo=github_repo,
                github_pr=github_pr,
                github_comment_id=github_comment_id,
                resolved=resolved,
                thread_id=thread_id,
            )
            self._store.save()
            return [outcome]

    def run_gitcode_note_mutation(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        action: str,
        gitcode_note_id: str,
        body: str = "",
    ) -> list[ProcessOutcome]:
        if not self._config.enable_github_comment_sync:
            return []
        target = self._config.mirror_map.resolve_gitcode_target(gitcode_owner, gitcode_repo)
        if target is None:
            return []
        sync_key = StateStore.gitcode_pr_key(gitcode_owner, gitcode_repo, gitcode_pr)
        with self._hold_pr(sync_key):
            if self._skip_terminal_pr(
                sync_key,
                context=(
                    f"gitcode {action} {gitcode_owner}/{gitcode_repo}!"
                    f"{gitcode_pr} note={gitcode_note_id}"
                ),
                skip_inactive=False,
            ):
                return []
            return self._run_gitcode_note_mutation_locked(
                target=target,
                gitcode_owner=gitcode_owner,
                gitcode_repo=gitcode_repo,
                gitcode_pr=gitcode_pr,
                sync_key=sync_key,
                action=action,
                gitcode_note_id=gitcode_note_id,
                body=body,
            )

    def _run_gitcode_note_mutation_locked(
        self,
        *,
        target: MirrorTarget,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        sync_key: str,
        action: str,
        gitcode_note_id: str,
        body: str,
    ) -> list[ProcessOutcome]:
        scanner = self._scanner_for(target)
        snapshot = scanner.scan_pr(gitcode_pr)
        github_repo = snapshot.metadata.github_repo if snapshot else ""
        github_pr = snapshot.metadata.github_pr if snapshot else 0
        head_sha = snapshot.metadata.head_sha if snapshot else ""
        from bot2_ci_writeback.sync.edit_delete import CommentEditDeleteSync

        gitcode = self._get_gitcode(target)
        sync = CommentEditDeleteSync(
            self._store,
            github=self._get_github(),
            gitcode_writeback=GitCodeWritebackService(gitcode),
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )
        if action == "deleted":
            result = sync.apply_gitcode_delete_to_github(
                sync_key=sync_key,
                github_repo=github_repo or "unknown/unknown",
                gitcode_comment_id=gitcode_note_id,
            )
        else:
            result = sync.apply_gitcode_edit_to_github(
                sync_key=sync_key,
                github_repo=github_repo or "unknown/unknown",
                github_pr=github_pr,
                gitcode_comment_id=gitcode_note_id,
                body=body,
                head_sha=head_sha,
            )
        self._store.save()
        return [
            ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha=head_sha,
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                writeback_ok=result.ok and not result.skipped,
                skipped=result.skipped,
                reason=f"gitcode_{action}:{result.reason or ('ok' if result.ok else 'fail')}",
            )
        ]

    def process_snapshot(self, snapshot: MirrorPRSnapshot) -> list[ProcessOutcome]:
        sync_key = self._sync_key(snapshot)
        with self._hold_pr(sync_key):
            return self._process_snapshot_locked(snapshot, sync_key)

    def _process_snapshot_locked(
        self,
        snapshot: MirrorPRSnapshot,
        sync_key: str,
    ) -> list[ProcessOutcome]:
        meta = snapshot.metadata
        outcomes: list[ProcessOutcome] = []

        if self._config.enable_gitcode_to_github_sync:
            terminal_writeback = False
            for ci in snapshot.ci_results:
                outcome = self._process_ci_result(snapshot, ci, sync_key)
                outcomes.append(outcome)
                if (
                    outcome.writeback_ok
                    and not outcome.skipped
                    and not outcome.stale
                    and ci.status.is_terminal
                ):
                    terminal_writeback = True

            # Legacy GitCode label/CI writeback is explicitly gated. GitHub
            # labels are mirrored to GitCode by Bot1 instead.
            label_outcome = self._maybe_sync_labels(
                snapshot,
                sync_key,
                suppress_running=terminal_writeback,
            )
            if label_outcome is not None:
                outcomes.append(label_outcome)

        if self._config.enable_github_comment_sync:
            outcomes.extend(self._reverse_sync_snapshot(snapshot))
        if (
            self._config.enable_gitcode_to_github_sync
            and self._config.enable_github_comment_sync
        ):
            outcomes.extend(self._resolve_sync_snapshot(snapshot))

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

    def _reverse_sync_snapshot(self, snapshot: MirrorPRSnapshot) -> list[ProcessOutcome]:
        target = self._resolve_target(snapshot)
        writeback = self._gitcode_writeback_for(
            target, github_repo=snapshot.metadata.github_repo
        )
        sync = ReverseCommentSync(
            self._store,
            self._get_github(),
            writeback,
            extra_bot_logins=self._config.github_bot_logins,
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
            max_comments_per_pr=self._config.max_comments_per_pr,
        )
        return sync.sync_snapshot(snapshot)

    def _resolve_sync_snapshot(self, snapshot: MirrorPRSnapshot) -> list[ProcessOutcome]:
        if not snapshot.github_pr_open:
            return []
        target = self._resolve_target(snapshot)
        gitcode = self._get_gitcode(target)
        from bot2_ci_writeback.sync.resolve import DiscussionResolveSync

        sync = DiscussionResolveSync(
            self._store,
            self._get_github(),
            gitcode,
            max_discussion_pages=(
                1 if self._config.max_comments_per_pr > 0 else 0
            ),
        )
        sync_key = self._sync_key(snapshot)
        return sync.sync_pr(
            sync_key=sync_key,
            gitcode_owner=snapshot.gitcode_owner,
            gitcode_repo=snapshot.gitcode_repo,
            gitcode_pr=snapshot.gitcode_pr_number,
            github_repo=snapshot.metadata.github_repo,
            github_pr=snapshot.metadata.github_pr,
            head_sha=snapshot.metadata.head_sha,
        )

    def _fresh_gitcode_ci_labels(self, snapshot: MirrorPRSnapshot) -> list[str] | None:
        """Re-fetch GitCode labels before regressing GitHub terminal → running."""
        target = self._resolve_target(snapshot)
        if target is None:
            return None
        try:
            client = self._get_gitcode(target)
            scanner = GitCodeScanner(
                client,
                target,
                max_comments_per_pr=0,
                comment_sync_mode=self._config.comment_sync_mode,
            )
            return scanner._list_labels(  # noqa: SLF001 — shared label source of truth
                snapshot.gitcode_pr_number,
                fetch_remote=True,
            )
        except Exception as exc:
            log(
                "bot2",
                f"fresh gitcode labels failed "
                f"gitcode_pr={snapshot.gitcode_pr_number}: {exc}",
            )
            return None

    def _maybe_sync_labels(
        self,
        snapshot: MirrorPRSnapshot,
        sync_key: str,
        *,
        suppress_running: bool = False,
    ) -> Optional[ProcessOutcome]:
        meta = snapshot.metadata
        # Sync the FULL GitCode label set to GitHub (no ci-* whitelist),
        # minus excluded labels (CLA gate state is GitCode-only).
        # CIStatus.UNKNOWN.value is an enum placeholder, never a real GitCode
        # label — drop it so a label-less PR does not gain a bogus GitHub tag.
        desired = tuple(
            label
            for label in snapshot.labels
            if label_syncable(label) and label != CIStatus.UNKNOWN.value
        )
        status = resolve_ci_status(labels=snapshot.labels)

        last_synced = self._store.get_last_synced_labels(sync_key)
        last_terminal = tuple(
            label
            for label in last_synced
            if label in {CIStatus.FAILED.value, CIStatus.SUCCESSFUL.value}
        )

        if status == CIStatus.RUNNING:
            if suppress_running:
                log(
                    "bot2",
                    f"skip running label sync {meta.github_repo}#{meta.github_pr} "
                    f"gitcode_pr={snapshot.gitcode_pr_number} — "
                    f"terminal writeback already applied this pass",
                )
                return None
            # Stale GitCode label reads often still show ci-running after
            # openJiuwen-bot already flipped to ci-failed. Confirm before
            # undoing a terminal label on GitHub.
            if last_terminal:
                fresh = self._fresh_gitcode_ci_labels(snapshot)
                if fresh is None:
                    log(
                        "bot2",
                        f"skip running label sync {meta.github_repo}#{meta.github_pr} "
                        f"gitcode_pr={snapshot.gitcode_pr_number} — "
                        f"cannot refresh labels after terminal {list(last_terminal)}",
                    )
                    return None
                status = resolve_ci_status(labels=fresh)
                # Keep CI labels canonical (single status) but pass all other
                # GitCode labels through unchanged (minus excluded labels).
                non_ci = [
                    label
                    for label in fresh
                    if status_from_label(label) is None and label_syncable(label)
                ]
                desired = (*non_ci, status.value)

        if desired == self._store.get_last_synced_labels(sync_key):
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
            labels=desired,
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
            # Stale head: never flip GitHub CI labels from this pass.
            return None

        svc = GitHubWritebackService(
            self._get_github(),
            enable_check_run=False,
            retry_attempts=self._config.writeback_retry_attempts,
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )
        try:
            applied = svc.align_labels(
                github_repo=meta.github_repo,
                github_pr=meta.github_pr,
                desired=desired,
                excluded=LABEL_SYNC_EXCLUDED,
            )
        except Exception as exc:
            outcome.error = str(exc)
            outcome.writeback_ok = False
            return outcome

        self._store.mark_labels_synced(sync_key, desired)
        outcome.writeback_ok = True
        log(
            "bot2",
            f"label sync ok {meta.github_repo}#{meta.github_pr} "
            f"gitcode_pr={snapshot.gitcode_pr_number} labels={list(desired)}"
            f" (added/removed={len(applied)})",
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
            payload = self._apply_missing_parent_reply_fallback(snapshot, payload)
            log(
                "bot2",
                f"reply fallback {meta.github_repo}#{meta.github_pr} "
                f"gc_comment={ci.gitcode_comment_id} parent={ci.parent_gitcode_comment_id} "
                f"— no GitHub parent mapping; posting conversation with attribution",
            )

        return self._execute_writeback(
            self._with_reply_target(payload, sync_key),
            base,
            sync_key=sync_key,
            gitcode_pr_number=snapshot.gitcode_pr_number,
            source_branch=snapshot.source_branch,
            target=self._resolve_target(snapshot),
        )

    def _parent_context_for_fallback(
        self,
        snapshot: MirrorPRSnapshot,
        parent_gitcode_comment_id: str,
    ) -> tuple[str, str]:
        parent_id = str(parent_gitcode_comment_id).strip()
        for item in snapshot.ci_results:
            if str(item.gitcode_comment_id or "").strip() != parent_id:
                continue
            author = (item.author or "").strip() or "unknown"
            summary = truncate_summary(item.comment_body or "")
            return author, summary or f"GitCode comment #{parent_id}"
        return "unknown", f"GitCode comment #{parent_id}"

    def _apply_missing_parent_reply_fallback(
        self,
        snapshot: MirrorPRSnapshot,
        payload: WritebackPayload,
    ) -> WritebackPayload:
        """Post top-level with attribution when GitHub cannot thread under parent."""
        parent_id = str(payload.parent_gitcode_comment_id or "").strip()
        author, summary = self._parent_context_for_fallback(snapshot, parent_id)
        body = (payload.comment_body or "").rstrip()
        attribution = f"> 回复 @{author} / 原评论摘要：{summary}"
        if attribution not in body:
            body = f"{body}\n\n{attribution}\n"
        return replace(
            payload,
            comment_body=body,
            # Avoid opening a brand-new DiffNote thread when we cannot attach.
            use_review_comment=False,
            review_path="",
            review_line=0,
            review_start_line=0,
            review_commit_sha="",
            review_side="RIGHT",
        )

    def _drain_pending(
        self,
        *,
        only_sync_key: Optional[str] = None,
    ) -> list[ProcessOutcome]:
        outcomes: list[ProcessOutcome] = []
        writeback = GitHubWritebackService(
            self._get_github(),
            enable_check_run=self._config.enable_check_run,
            retry_attempts=self._config.writeback_retry_attempts,
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )
        validator = HeadShaValidator(self._get_github())

        max_attempts = self._config.pending_max_attempts
        for item in self._store.list_pending():
            payload = pending_to_payload(item)
            target = self._config.mirror_map.resolve(payload.github_repo)
            sync_key = StateStore.gitcode_pr_key(
                target.gitcode_owner if target else "",
                target.gitcode_repo if target else "",
                item.gitcode_pr_number,
            )
            if only_sync_key is not None and sync_key != only_sync_key:
                continue
            with self._hold_pr(sync_key):
                outcomes.extend(
                    self._drain_one_pending(
                        item,
                        payload=payload,
                        sync_key=sync_key,
                        target=target,
                        writeback=writeback,
                        validator=validator,
                        max_attempts=max_attempts,
                    )
                )
        return outcomes

    def _drain_one_pending(
        self,
        item: PendingWriteback,
        *,
        payload: WritebackPayload,
        sync_key: str,
        target: Optional[MirrorTarget],
        writeback: GitHubWritebackService,
        validator: HeadShaValidator,
        max_attempts: int,
    ) -> list[ProcessOutcome]:
        outcomes: list[ProcessOutcome] = []
        if max_attempts > 0 and item.attempts >= max_attempts:
            self._store.remove_pending(payload)
            log(
                "bot2",
                f"pending abandoned {payload.github_repo}#{payload.github_pr} "
                f"gc_comment={payload.gitcode_comment_id} "
                f"attempts={item.attempts} last_error={item.last_error}",
            )
            outcomes.append(
                ProcessOutcome(
                    github_repo=payload.github_repo,
                    github_pr=payload.github_pr,
                    head_sha=payload.head_sha,
                    gitcode_pr_number=item.gitcode_pr_number,
                    ci_status=payload.status.value,
                    gitcode_comment_id=payload.gitcode_comment_id,
                    skipped=True,
                    reason="pending_abandoned",
                    error=item.last_error,
                )
            )
            return outcomes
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
            return outcomes

        outcome = self._execute_writeback(
            payload,
            base,
            sync_key=sync_key,
            gitcode_pr_number=item.gitcode_pr_number,
            source_branch=item.source_branch,
            writeback=writeback,
            target=target,
        )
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
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )
        try:
            result = svc.writeback(payload)
        except Exception as exc:
            base.error = str(exc)
            base.writeback_ok = False
            kept = self._store.enqueue_pending(
                payload,
                gitcode_pr_number=gitcode_pr_number,
                source_branch=source_branch,
                created_at=_utc_now(),
                error=str(exc),
                max_attempts=self._config.pending_max_attempts,
            )
            if kept:
                log(
                    "bot2",
                    f"writeback failed {payload.github_repo}#{payload.github_pr} "
                    f"head_sha={payload.head_sha} stale={payload.stale} "
                    f"gc_comment={payload.gitcode_comment_id} — queued for retry: {exc}",
                )
            else:
                base.skipped = True
                base.reason = "pending_abandoned"
                log(
                    "bot2",
                    f"writeback abandoned {payload.github_repo}#{payload.github_pr} "
                    f"gc_comment={payload.gitcode_comment_id} "
                    f"max_attempts={self._config.pending_max_attempts}: {exc}",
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
                if self._config.enable_github_comment_sync:
                    from bot2_ci_writeback.sync.comment_hash import hash_comment_body
                    from bot2_ci_writeback.sync.issue_links import (
                        format_github_forward_comment,
                    )

                    outbound = format_github_forward_comment(
                        head_sha=payload.head_sha,
                        body=payload.comment_body,
                        stale=payload.stale,
                        github_repo=payload.github_repo,
                        issue_index=self._issue_index,
                        pr_index=self._pr_index,
                        bot4_pr_index=self._bot4_pr_index,
                        bot4_meta_resolver=self._bot4_meta_resolver,
                    )
                    self._store.set_comment_sync_meta(
                        sync_key,
                        gitcode_comment_id=str(payload.gitcode_comment_id),
                        github_comment_id=int(result.comment_id),
                        body_hash=hash_comment_body(outbound),
                        last_write_source="gitcode",
                        last_write_at=_utc_now(),
                        kind=result.comment_kind or "issue",
                    )
        if payload.status.is_terminal and not payload.stale:
            self._store.mark_labels_synced(sync_key, (payload.status.value,))
        self._store.remove_pending(payload)
        base.writeback_ok = True
        base.skipped = False
        if not base.reason:
            base.reason = "stale_writeback" if payload.stale else "writeback"
        return base

    def _process_cleanup(self, snapshot: MirrorPRSnapshot) -> ProcessOutcome:
        sync_key = self._sync_key(snapshot)
        with self._hold_pr(sync_key):
            return self._process_cleanup_locked(snapshot, sync_key)

    def _process_cleanup_locked(
        self,
        snapshot: MirrorPRSnapshot,
        sync_key: str,
    ) -> ProcessOutcome:
        meta = snapshot.metadata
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
