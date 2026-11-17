"""Idempotent GitHub PR event orchestration."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot1_pr_mirror.bot0_export_filter import is_bot0_export_event
from bot1_pr_mirror.bot4_sync_filter import is_bot4_sync_event
from bot1_pr_mirror.body_rewrite import rewrite_github_pr_body_for_gitcode
from bot1_pr_mirror.bot3_registry import (
    lookup_gitcode_issue_by_github,
    lookup_github_issue_by_gitcode,
)
from bot1_pr_mirror.branch_repo import (
    BranchRepoForkDeferred,
    ensure_branch_repo_forked,
    is_gitcode_rate_limited,
)
from bot1_pr_mirror.config import Bot1Config
from bot1_pr_mirror.git_sync import GitMirrorSync, GitSyncError
from bot1_pr_mirror.gitcode_mirror import GitCodeMirrorService, is_missing_mirror_branch_error, parse_duplicate_open_mr_number
from bot1_pr_mirror.github_client import GitHubPRClient
from bot1_pr_mirror.github_pr_gate import GitHubPRGate
from bot1_pr_mirror.github_retry import call_github_with_retry, resolve_github_token
from bot1_pr_mirror.issue_link_adapters import (
    from_shared_pending,
    from_shared_tombstone,
    to_shared_pairs,
    to_shared_tombstone,
)
from bot1_pr_mirror.issue_links import (
    MANAGED_BLOCK_END,
    MANAGED_BLOCK_START,
    ReverseIssueLinkPlan,
    SideLinkObservation,
    list_legacy_bot1_github_issue_numbers,
    list_legacy_bot1_gitcode_issue_numbers,
    parse_github_related_issue_numbers,
    parse_gitcode_related_issue_numbers,
    plan_issue_link_reconcile,
    plan_issue_links,
    plan_reverse_issue_links,
    related_issues_block_hash,
    resolve_desired_issue_pairs,
    resolve_desired_reverse_issue_pairs,
)
from bot1_pr_mirror.models.events import PullRequestEvent
from bot1_pr_mirror.models.state import (
    Bot2Fields,
    IssueLinkPair,
    MirrorSnapshot,
    MirrorSyncRecord,
    PendingPR,
    ProcessResult,
)
from bot1_pr_mirror.naming import mirror_branch_name
from bot1_pr_mirror.state.base import StateStore
from shared.config.mirror_map import MirrorTarget
from shared.logging.console import log
from shared.utils.sha import normalize_sha

_split_github_repo = GitHubPRClient.split_repo


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merge_issue_pairs(
    existing: list[tuple[int, int]],
    *,
    reverse_pairs: list[tuple[int, int]],
    reverse_github_managed: set[int],
) -> list[tuple[int, int]]:
    """Keep non-reverse pairs and replace reverse-managed GitHub sides with new pairs."""
    kept: list[tuple[int, int]] = []
    seen_github: set[int] = set()
    seen_gitcode: set[int] = set()

    def _add(github_n: int, gitcode_n: int) -> None:
        if github_n <= 0 or gitcode_n <= 0:
            return
        if github_n in seen_github or gitcode_n in seen_gitcode:
            return
        seen_github.add(github_n)
        seen_gitcode.add(gitcode_n)
        kept.append((github_n, gitcode_n))

    for github_n, gitcode_n in reverse_pairs:
        _add(github_n, gitcode_n)

    for github_n, gitcode_n in existing:
        if github_n in reverse_github_managed:
            continue
        _add(github_n, gitcode_n)

    return kept


def _is_git_push_denied(exc: GitSyncError) -> bool:
    text = str(exc).lower()
    return "403" in text or "not allowed to push" in text or "permission denied" in text


def _branch_repo_mr_create_denied_result(
    *,
    event: PullRequestEvent,
    head_sha: str,
    mirror_branch: str,
) -> ProcessResult:
    return ProcessResult(
        action=event.action,
        state_key=event.state_key,
        skipped=True,
        reason="branch_repo_mr_create_denied",
        head_sha=head_sha,
        mirror_branch=mirror_branch,
    )


class PREventHandler:
    def __init__(
        self,
        config: Bot1Config,
        store: StateStore,
        *,
        git_sync: Optional[GitMirrorSync] = None,
        gitcode_client: Optional[GitCode] = None,
    ) -> None:
        self._config = config
        self._store = store
        self._git_sync = git_sync
        self._gitcode_client = gitcode_client
        self._gitcode_clients: dict[tuple[str, str], GitCode] = {}
        self._gitcode_branch_clients: dict[tuple[str, str], GitCode] = {}
        self._owns_gitcode = gitcode_client is None

    def close(self) -> None:
        if self._owns_gitcode:
            for client in self._gitcode_clients.values():
                client.close()
            for client in self._gitcode_branch_clients.values():
                client.close()
            self._gitcode_clients.clear()
            self._gitcode_branch_clients.clear()
        if self._gitcode_client is not None:
            self._gitcode_client.close()

    def __enter__(self) -> "PREventHandler":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _gitcode(self, target: MirrorTarget) -> GitCode:
        if self._gitcode_client is not None:
            return self._gitcode_client
        key = (target.gitcode_owner, target.gitcode_repo)
        if key not in self._gitcode_clients:
            self._gitcode_clients[key] = GitCode(
                api_key=self._config.gitcode_token,
                owner=target.gitcode_owner,
                repo=target.gitcode_repo,
            )
        return self._gitcode_clients[key]

    def _gitcode_branch(self, target: MirrorTarget) -> GitCode:
        """GitCode client for external branch repo (fork/push/branch API)."""
        if not target.uses_external_branch_repo:
            return self._gitcode(target)
        if self._gitcode_client is not None:
            return self._gitcode_client
        key = (target.branch_repo_owner, target.branch_repo_name)
        if key not in self._gitcode_branch_clients:
            self._gitcode_branch_clients[key] = GitCode(
                api_key=self._config.gitcode_branch_token,
                owner=target.branch_repo_owner,
                repo=target.branch_repo_name,
            )
        return self._gitcode_branch_clients[key]

    def _mirror_service(self, target: MirrorTarget) -> GitCodeMirrorService:
        branch_client = (
            self._gitcode_branch(target) if target.uses_external_branch_repo else None
        )
        return GitCodeMirrorService(
            self._gitcode(target),
            branch_client=branch_client,
            mr_owner=target.gitcode_owner,
            mr_repo=target.gitcode_repo,
            branch_owner=target.branch_repo_owner,
            branch_repo=target.branch_repo_name,
            codearts_test_env=self._config.codearts_test_env,
            gitcode_testers=self._config.gitcode_testers,
        )

    def _git_syncer(self, event: PullRequestEvent, target: MirrorTarget) -> GitMirrorSync:
        if self._git_sync is not None:
            return self._git_sync
        owner, repo = GitHubPRClient.split_repo(event.base_repo)
        github_url = self._config.github_clone_url_template.format(
            token=resolve_github_token(self._config, event.github_repo),
            owner=owner,
            repo=repo,
        )
        return GitMirrorSync(
            workdir=self._config.git_workdir / event.base_repo.replace("/", "__"),
            github_remote_url=github_url,
            gitcode_remote_url=self._config.gitcode_remote_url(target),
        )

    def _resolve_target(self, event: PullRequestEvent) -> Optional[MirrorTarget]:
        target = self._config.resolve_mirror(event.github_repo)
        if target is None:
            log(
                "bot1",
                f"skip unmapped github repo {event.github_repo} "
                f"(configured: {self._config.mirror_map.mapped_github_repos()})",
            )
        return target

    def _mirror_source_body(self, event: PullRequestEvent) -> str:
        """GitHub PR body rewritten for the GitCode mirror description."""
        return rewrite_github_pr_body_for_gitcode(
            event.pr_body,
            github_repo=event.github_repo,
            bot3_state_file=self._config.bot3_state_file,
            store=self._store,
            bot4_state_file=self._config.bot4_state_file,
            bot0_state_files=self._config.bot0_state_files,
            mirror_map=self._config.mirror_map,
        )

    def _ensure_pr_pair_visibility(
        self,
        *,
        github_repo: str,
        github_pr: int,
        gitcode_pr_number: int,
        mirror: GitCodeMirrorService,
        state_key: str,
        record: MirrorSyncRecord | None = None,
    ) -> bool:
        """Write visible Paired line on both bodies once per mirror.

        Skips when ``record.pair_line_ok`` is already set. Not used on the
        issue-link poller path (no historical backfill).
        """
        if record is not None and record.pair_line_ok:
            return True
        if int(gitcode_pr_number) <= 0 or int(github_pr) <= 0:
            return False
        gc_ok = False
        try:
            gc_ok = mirror.ensure_pr_pair_line(
                gitcode_pr_number,
                github_pr=github_pr,
                gitcode_mr=gitcode_pr_number,
                github_repo=github_repo,
            )
            if not gc_ok:
                log(
                    "bot1",
                    f"gitcode pair line not confirmed for {state_key} "
                    f"mr=#{gitcode_pr_number}",
                )
        except Exception as exc:  # noqa: BLE001
            log(
                "bot1",
                f"gitcode pair line warning for {state_key} "
                f"mr=#{gitcode_pr_number}: {exc}",
            )

        owner, repo = _split_github_repo(github_repo)

        def _run(token: str) -> bool:
            with GitHubPRClient(
                token,
                timeout=self._config.github_api_timeout_seconds,
            ) as client:
                return client.ensure_pr_pair_line(
                    owner,
                    repo,
                    github_pr,
                    github_pr=github_pr,
                    gitcode_mr=gitcode_pr_number,
                    gitcode_owner=mirror.mr_owner,
                    gitcode_repo=mirror.mr_repo,
                )

        gh_ok = False
        try:
            gh_ok = bool(
                call_github_with_retry(
                    self._config,
                    _run,
                    log_label=f"github pair line {state_key}",
                    github_repo=github_repo,
                )
            )
            if not gh_ok:
                log(
                    "bot1",
                    f"github pair line not confirmed for {state_key}",
                )
        except Exception as exc:  # noqa: BLE001
            log(
                "bot1",
                f"github pair line warning for {state_key}: {exc}",
            )

        ok = bool(gc_ok and gh_ok)
        if ok and record is not None and not record.pair_line_ok:
            record.pair_line_ok = True
            self._store.upsert_sync(record)
        return ok

    def _list_github_closing_issues(self, event: PullRequestEvent) -> list[int]:
        owner, repo = _split_github_repo(event.github_repo)

        def _run(token: str) -> list[int]:
            with GitHubPRClient(
                token,
                timeout=self._config.github_api_timeout_seconds,
            ) as client:
                return client.list_closing_issue_numbers(
                    owner,
                    repo,
                    event.github_pr,
                    pr_body=event.pr_body,
                )

        try:
            result = call_github_with_retry(
                self._config,
                _run,
                log_label=f"closing issues {event.state_key}",
                github_repo=event.github_repo,
            )
        except Exception as exc:
            log("bot1", f"closing issues lookup warning for {event.state_key}: {exc}")
            return []
        if not isinstance(result, list):
            return []
        numbers: list[int] = []
        seen: set[int] = set()
        for item in result:
            try:
                number = int(item)
            except (TypeError, ValueError):
                continue
            if number in seen:
                continue
            seen.add(number)
            numbers.append(number)
        return numbers

    def _plan_mirror_issue_links(
        self,
        event: PullRequestEvent,
        target: MirrorTarget,
        *,
        extra_github_issues: Optional[list[int]] = None,
        ignore_github_numbers: Optional[list[int]] = None,
    ):
        github_numbers = list(self._list_github_closing_issues(event))
        for number in extra_github_issues or []:
            if number not in github_numbers:
                github_numbers.append(number)

        bot3_path = self._config.bot3_state_file
        preferred = f"{target.gitcode_owner}/{target.gitcode_repo}"

        def _lookup(github_issue: int) -> Optional[tuple[str, int]]:
            if bot3_path is None:
                return None
            mapping = lookup_gitcode_issue_by_github(
                bot3_path,
                github_repo=event.github_repo,
                github_issue_number=github_issue,
                mirror_map=self._config.mirror_map,
            )
            if mapping is None:
                return None
            return mapping.gitcode_repo, mapping.gitcode_issue_number

        return plan_issue_links(
            github_issue_numbers=github_numbers,
            lookup=_lookup,
            preferred_gitcode_repo=preferred,
            ignore_github_numbers=ignore_github_numbers or (),
        )

    def _apply_issue_links(
        self,
        *,
        event: PullRequestEvent,
        target: MirrorTarget,
        mirror: GitCodeMirrorService,
        record: MirrorSyncRecord,
        plan_extra_github: Optional[list[int]] = None,
    ) -> MirrorSyncRecord:
        if record.gitcode_pr_number is None:
            return record
        try:
            # Reverse-sync Bot1 writes must not be treated as human GitHub links.
            ignore_github = list(record.linked_github_issues)
            github_closing = [
                n
                for n in self._list_github_closing_issues(event)
                if n not in set(ignore_github)
            ]
            extras = (
                plan_extra_github
                if plan_extra_github is not None
                else record.pending_github_issue_links
            )
            # Only retry pending issues that GitHub still lists (supports unlink).
            closing_set = set(github_closing)
            extras_still_closing = [
                n
                for n in (extras or [])
                if n in closing_set and n not in set(ignore_github)
            ]
            plan = self._plan_mirror_issue_links(
                event,
                target,
                extra_github_issues=extras_still_closing,
                ignore_github_numbers=ignore_github,
            )

            previous_pairs = list(record.linked_issue_pairs)
            if not previous_pairs and record.linked_gitcode_issues:
                previous_pairs = [(0, n) for n in record.linked_gitcode_issues]

            pairs, desired_gitcode = resolve_desired_issue_pairs(
                plan=plan,
                previous_pairs=previous_pairs,
                github_closing=github_closing,
            )
            confirmed = mirror.ensure_issue_links(
                record.gitcode_pr_number,
                desired_gitcode,
            )
            confirmed_set = set(confirmed)

            reverse_keep = [
                (gh, gc)
                for gh, gc in previous_pairs
                if gh in set(record.linked_github_issues) and gh > 0 and gc > 0
            ]
            if not desired_gitcode:
                forward_pairs: list[tuple[int, int]] = []
                record.linked_gitcode_issues = []
            else:
                forward_pairs = [
                    (gh, gc) for gh, gc in pairs if gc in confirmed_set
                ]
                record.linked_gitcode_issues = list(confirmed)

            merged: list[tuple[int, int]] = []
            seen_gh: set[int] = set()
            seen_gc: set[int] = set()
            for gh, gc in forward_pairs + reverse_keep:
                if gh <= 0 or gc <= 0 or gh in seen_gh or gc in seen_gc:
                    continue
                seen_gh.add(gh)
                seen_gc.add(gc)
                merged.append((gh, gc))
            record.linked_issue_pairs = merged

            record.pending_github_issue_links = [
                n for n in plan.pending_github if n in closing_set
            ]
            if record.pending_github_issue_links:
                log(
                    "bot1",
                    f"issue links pending bot3 mapping for {event.state_key}: "
                    f"github issues {record.pending_github_issue_links}",
                )
            elif desired_gitcode:
                log(
                    "bot1",
                    f"issue links ready for {event.state_key}: "
                    f"gitcode issues {desired_gitcode}",
                )
            elif previous_pairs and not reverse_keep:
                log(
                    "bot1",
                    f"issue links cleared for {event.state_key} (none linked on GitHub)",
                )
            if plan.ignored_github:
                log(
                    "bot1",
                    f"issue links ignored reverse echoes for {event.state_key}: "
                    f"github issues {plan.ignored_github}",
                )
        except Exception as exc:
            log(
                "bot1",
                f"issue-link sync warning for {event.state_key}: {exc}",
            )
        return record

    def reconcile_issue_links(self, record: MirrorSyncRecord) -> MirrorSyncRecord:
        """Plan and materialize one symmetric issue-link state on both PRs."""
        if record.gitcode_pr_number is None:
            return record
        try:
            target = self._config.resolve_mirror(record.github_repo)
            if target is None:
                return record
            owner, repo = _split_github_repo(record.github_repo)
            mirror = self._mirror_service(target)

            def _read_github(token: str) -> tuple[Optional[list[int]], str]:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    body = str(
                        client.get_pull_request(owner, repo, record.github_pr).get("body")
                        or ""
                    )
                    # GraphQL-only: body ``Fixes #N`` must not mask UI unlink.
                    native = client.fetch_closing_issue_numbers_graphql(
                        owner,
                        repo,
                        record.github_pr,
                    )
                    return native, body

            github_native_or_none, github_body = call_github_with_retry(
                self._config,
                _read_github,
                log_label=f"issue links read {record.state_key}",
                github_repo=record.github_repo,
            )
            github_native_ok = github_native_or_none is not None
            github_native = list(github_native_or_none or [])
            gitcode_links, gitcode_body = mirror.read_issue_link_observation(
                record.gitcode_pr_number
            )
            github_managed_issues = parse_github_related_issue_numbers(github_body)
            gitcode_managed_issues = parse_gitcode_related_issue_numbers(gitcode_body)
            github_observation = SideLinkObservation(
                native_github_issues=list(github_native),
                managed_issues=github_managed_issues,
                managed_block_hash=(
                    related_issues_block_hash(github_body)
                    if (
                        MANAGED_BLOCK_START in github_body
                        and MANAGED_BLOCK_END in github_body
                    )
                    else None
                ),
                legacy_github_issues=list_legacy_bot1_github_issue_numbers(
                    github_body
                ),
            )
            gitcode_observation = SideLinkObservation(
                native_gitcode_issues=list(gitcode_links.api_numbers),
                managed_issues=gitcode_managed_issues,
                managed_block_hash=(
                    related_issues_block_hash(gitcode_body)
                    if (
                        MANAGED_BLOCK_START in gitcode_body
                        and MANAGED_BLOCK_END in gitcode_body
                    )
                    else None
                ),
                legacy_gitcode_issues=list_legacy_bot1_gitcode_issue_numbers(
                    gitcode_body,
                    owner=target.gitcode_owner,
                    repo=target.gitcode_repo,
                ),
            )
            bot3_path = self._config.bot3_state_file
            preferred_gitcode_repo = f"{target.gitcode_owner}/{target.gitcode_repo}"

            def _lookup_from_github(issue: int) -> Optional[tuple[str, int]]:
                if bot3_path is None:
                    return None
                mapping = lookup_gitcode_issue_by_github(
                    bot3_path,
                    github_repo=record.github_repo,
                    github_issue_number=issue,
                    mirror_map=self._config.mirror_map,
                )
                if mapping is None:
                    return None
                return mapping.gitcode_repo, mapping.gitcode_issue_number

            def _lookup_from_gitcode(issue: int) -> Optional[tuple[str, int]]:
                if bot3_path is None:
                    return None
                mapping = lookup_github_issue_by_gitcode(
                    bot3_path,
                    gitcode_repo=preferred_gitcode_repo,
                    gitcode_issue_number=issue,
                    mirror_map=self._config.mirror_map,
                )
                if mapping is None:
                    return None
                return mapping.github_repo, mapping.github_issue_number

            known_pairs = to_shared_pairs(record.known_pairs)
            shared_tombstones = [
                to_shared_tombstone(tombstone) for tombstone in record.tombstones
            ]
            plan = plan_issue_link_reconcile(
                known_pairs=known_pairs,
                tombstones=shared_tombstones,
                github=github_observation,
                gitcode=gitcode_observation,
                last_github_managed_hash=record.github_managed_block_hash,
                last_gitcode_managed_hash=record.gitcode_managed_block_hash,
                lookup_from_github=_lookup_from_github,
                lookup_from_gitcode=_lookup_from_gitcode,
                preferred_github_repo=record.github_repo,
                preferred_gitcode_repo=preferred_gitcode_repo,
                now_iso=_utc_now(),
                prev_github_native_issues=list(record.last_github_native_issues),
                github_native_observation_ok=github_native_ok,
            )

            github_ok = False
            gitcode_ok = False
            try:
                def _write_github(
                    token: str,
                ) -> Optional[tuple[list[tuple[int, int]], Optional[str]]]:
                    with GitHubPRClient(
                        token,
                        timeout=self._config.github_api_timeout_seconds,
                    ) as client:
                        return client.ensure_related_issues_block(
                            owner,
                            repo,
                            record.github_pr,
                            plan.desired_pairs,
                            github_repo=record.github_repo,
                            gitcode_owner=target.gitcode_owner,
                            gitcode_repo=target.gitcode_repo,
                        )

                github_result = call_github_with_retry(
                    self._config,
                    _write_github,
                    log_label=f"issue links write {record.state_key}",
                    github_repo=record.github_repo,
                )
                if github_result is not None:
                    written, block_hash = github_result
                    github_ok = written == plan.desired_pairs
                    if github_ok:
                        record.github_managed_block_hash = block_hash
            except Exception as exc:
                log("bot1", f"github issue-link materialize warning for {record.state_key}: {exc}")

            try:
                gitcode_result = mirror.ensure_related_issues_block(
                    record.gitcode_pr_number,
                    plan.desired_pairs,
                    github_repo=record.github_repo,
                    gitcode_owner=target.gitcode_owner,
                    gitcode_repo=target.gitcode_repo,
                )
                if gitcode_result is not None:
                    written, block_hash = gitcode_result
                    gitcode_ok = written == plan.desired_pairs
                    if gitcode_ok:
                        record.gitcode_managed_block_hash = block_hash
            except Exception as exc:
                if is_gitcode_rate_limited(exc):
                    raise
                log("bot1", f"gitcode issue-link materialize warning for {record.state_key}: {exc}")

            if github_ok and gitcode_ok:
                record.known_pairs = [
                    IssueLinkPair(github_issue=github_n, gitcode_issue=gitcode_n)
                    for github_n, gitcode_n in plan.desired_pairs
                ]
            record.tombstones = [
                from_shared_tombstone(tombstone) for tombstone in plan.tombstones
            ]
            record.pending_issue_links = [
                from_shared_pending(pending) for pending in plan.pending
            ]
            if github_native_ok:
                record.last_github_native_issues = list(github_native)
            self._store.upsert_sync(record)
            return record
        except Exception as exc:
            if is_gitcode_rate_limited(exc):
                raise
            log(
                "bot1",
                f"issue-link reconcile warning for {record.state_key}: {exc}",
            )
            return record

    def sync_pending_issue_links(self, record: MirrorSyncRecord) -> MirrorSyncRecord:
        """Backward-compatible alias for :meth:`reconcile_issue_links`."""
        return self.reconcile_issue_links(record)

    def _reconcile_issue_links_after_sync(self, record: MirrorSyncRecord) -> None:
        """Best-effort issue-link reconcile right after a successful mirror sync."""
        if record.gitcode_pr_number is None:
            return
        try:
            self.reconcile_issue_links(record)
        except Exception as exc:  # noqa: BLE001 - never fail the mirror sync
            log(
                "bot1",
                f"post-sync issue-link reconcile warning for {record.state_key}: {exc}",
            )

    def _plan_reverse_mirror_issue_links(
        self,
        *,
        github_repo: str,
        target: MirrorTarget,
        mirror: GitCodeMirrorService,
        record: MirrorSyncRecord,
    ):
        if record.gitcode_pr_number is None:
            return ReverseIssueLinkPlan(mapped=[], pending_gitcode=[], ignored_gitcode=[])

        link_set = mirror.read_linked_issue_set(record.gitcode_pr_number)
        bot3_path = self._config.bot3_state_file
        preferred = github_repo
        gitcode_repo = f"{target.gitcode_owner}/{target.gitcode_repo}"
        # Forward-sync body writes must not be echoed back to GitHub.
        ignore = list(record.linked_gitcode_issues)

        def _lookup(gitcode_issue: int) -> Optional[tuple[str, int]]:
            if bot3_path is None:
                return None
            mapping = lookup_github_issue_by_gitcode(
                bot3_path,
                gitcode_repo=gitcode_repo,
                gitcode_issue_number=gitcode_issue,
                mirror_map=self._config.mirror_map,
            )
            if mapping is None:
                return None
            return mapping.github_repo, mapping.github_issue_number

        return plan_reverse_issue_links(
            link_set=link_set,
            lookup=_lookup,
            preferred_github_repo=preferred,
            ignore_gitcode_numbers=ignore,
        )

    def _apply_reverse_issue_links(
        self,
        *,
        event: PullRequestEvent,
        target: MirrorTarget,
        mirror: GitCodeMirrorService,
        record: MirrorSyncRecord,
    ) -> MirrorSyncRecord:
        """Write GitCode associations onto the GitHub PR body and update state.

        Failures are logged and swallowed so PR mirror flow is not interrupted.
        """
        if record.gitcode_pr_number is None:
            return record
        try:
            link_set = mirror.read_linked_issue_set(record.gitcode_pr_number)
            gitcode_linked = list(link_set.all_numbers)
            plan = self._plan_reverse_mirror_issue_links(
                github_repo=event.github_repo,
                target=target,
                mirror=mirror,
                record=record,
            )
            previous_pairs = list(record.linked_issue_pairs)
            previous_reverse_github = set(record.linked_github_issues)
            pairs, desired_github = resolve_desired_reverse_issue_pairs(
                plan=plan,
                previous_pairs=previous_pairs,
                gitcode_linked=gitcode_linked,
            )

            owner, repo = _split_github_repo(event.github_repo)

            def _run(token: str) -> list[int]:
                with GitHubPRClient(
                    token,
                    timeout=self._config.github_api_timeout_seconds,
                ) as client:
                    return client.ensure_closing_issue_links(
                        owner,
                        repo,
                        event.github_pr,
                        desired_github,
                    )

            confirmed = call_github_with_retry(
                self._config,
                _run,
                log_label=f"reverse issue links {event.state_key}",
                github_repo=event.github_repo,
            )
            if not isinstance(confirmed, list):
                confirmed = []
            confirmed_set = set(confirmed)

            reverse_pairs: list[tuple[int, int]] = [
                (gh, gc) for gh, gc in pairs if gh in confirmed_set
            ]
            managed_for_merge = previous_reverse_github | confirmed_set | set(
                desired_github
            )
            record.linked_issue_pairs = _merge_issue_pairs(
                previous_pairs,
                reverse_pairs=reverse_pairs,
                reverse_github_managed=managed_for_merge,
            )
            record.linked_github_issues = list(confirmed)
            linked_still = set(gitcode_linked)
            record.pending_gitcode_issue_links = [
                n for n in plan.pending_gitcode if n in linked_still
            ]

            if record.pending_gitcode_issue_links:
                log(
                    "bot1",
                    f"reverse issue links pending bot3 mapping for {event.state_key}: "
                    f"gitcode issues {record.pending_gitcode_issue_links}",
                )
            elif desired_github:
                log(
                    "bot1",
                    f"reverse issue links ready for {event.state_key}: "
                    f"github issues {desired_github}",
                )
            elif previous_pairs and not confirmed:
                log(
                    "bot1",
                    f"reverse issue links cleared for {event.state_key} "
                    f"(none linked on GitCode after ignore)",
                )
            if plan.ignored_gitcode:
                log(
                    "bot1",
                    f"reverse issue links ignored forward echoes for {event.state_key}: "
                    f"gitcode issues {plan.ignored_gitcode}",
                )
        except Exception as exc:
            log(
                "bot1",
                f"reverse issue-link sync warning for {event.state_key}: {exc}",
            )
        return record

    def apply_reverse_issue_links(self, record: MirrorSyncRecord) -> MirrorSyncRecord:
        """Public entry: sync GitCode MR links onto the mapped GitHub PR + state.

        Failures are logged only and never raise to the poller/main flow.
        """
        if record.gitcode_pr_number is None:
            return record
        try:
            target = self._config.resolve_mirror(record.github_repo)
            if target is None:
                return record
            event = PullRequestEvent(
                action="synchronize",
                delivery_id="",
                github_pr=record.github_pr,
                head_repo=record.github_repo,
                head_ref=record.base_branch or "main",
                head_sha=record.last_head_sha or "0" * 40,
                base_repo=record.github_repo,
                base_ref=record.base_branch or "main",
                base_sha=record.last_base_sha or "0" * 40,
                merged=False,
                pr_title="",
                pr_url="",
                github_user="",
                pr_body="",
            )
            mirror = self._mirror_service(target)
            updated = self._apply_reverse_issue_links(
                event=event,
                target=target,
                mirror=mirror,
                record=record,
            )
            self._store.upsert_sync(updated)
            return updated
        except Exception as exc:
            log(
                "bot1",
                f"reverse issue-link reconcile warning for {record.state_key}: {exc}",
            )
            return record

    def handle(self, event: PullRequestEvent) -> ProcessResult:
        head_sha = normalize_sha(event.head_sha)
        mirror_branch = mirror_branch_name(event.github_pr, head_sha)

        if event.delivery_id and self._store.is_delivery_processed(event.delivery_id):
            log("bot1", f"skip duplicate delivery {event.delivery_id}")
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="duplicate_delivery",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        if event.is_cleanup:
            result = self._handle_cleanup(event)
        else:
            result = self._handle_sync(event)

        # Unmapped repos must not consume the delivery id: production and studio
        # may share state while only one maps the repo. Marking here would make
        # the mapped instance see duplicate_delivery and never enqueue.
        if event.delivery_id and result.reason != "unmapped_github_repo":
            self._store.mark_delivery_processed(
                event.delivery_id,
                action=event.action,
                state_key=event.state_key,
            )
        return result

    def _ensure_mirror_branch_pushed(
        self,
        *,
        event: PullRequestEvent,
        target: MirrorTarget,
        mirror: GitCodeMirrorService,
        mirror_branch: str,
        head_sha: str,
        force: bool = False,
    ) -> tuple[str, Optional[ProcessResult]]:
        """Fetch GitHub PR head and push mirror branch when missing or stale."""
        if self._config.skip_git_sync:
            if not mirror.mirror_branch_exists(mirror_branch):
                log(
                    "bot1",
                    f"mirror branch {mirror_branch} missing for {event.state_key} "
                    f"but BOT1_SKIP_GIT_SYNC=1",
                )
            return head_sha, None

        if not force and mirror.branch_points_to_sha(mirror_branch, head_sha):
            return head_sha, None

        reason = "missing" if not mirror.mirror_branch_exists(mirror_branch) else "stale"
        log(
            "bot1",
            f"mirror branch {mirror_branch} {reason} for {event.state_key}; "
            f"pushing GitHub PR #{event.github_pr} head",
        )
        git_sync = self._git_syncer(event, target)
        try:
            head_sha = normalize_sha(
                git_sync.fetch_pr_head_sha(event.github_pr, expected_sha=event.head_sha)
            )
            git_sync.push_pr_head_to_mirror_branch(mirror_branch)
        except GitSyncError as exc:
            if target.uses_external_branch_repo and _is_git_push_denied(exc):
                log(
                    "bot1",
                    f"git push denied for {target.branch_full_name}: {exc}. "
                    f"Set GITCODE_BRANCH_TOKEN to a token with push access on that repo.",
                )
                return head_sha, ProcessResult(
                    action=event.action,
                    state_key=event.state_key,
                    skipped=True,
                    reason="branch_repo_push_denied",
                    head_sha=head_sha,
                    mirror_branch=mirror_branch,
                )
            raise
        return head_sha, None

    def _create_mirror_pr_with_branch_retry(
        self,
        *,
        event: PullRequestEvent,
        target: MirrorTarget,
        mirror: GitCodeMirrorService,
        mirror_branch: str,
        head_sha: str,
        mirror_fields: dict,
    ) -> tuple[Optional[int], str, Optional[ProcessResult]]:
        try:
            return mirror.create_mirror_pr(**mirror_fields), head_sha, None
        except GitCodeAPIError as exc:
            duplicate = parse_duplicate_open_mr_number(exc)
            if duplicate is not None and mirror.is_mirror_pr_open(duplicate):
                mirror.update_mirror_pr(duplicate, **mirror_fields)
                log(
                    "bot1",
                    f"reusing mirror PR #{duplicate} after duplicate-open error "
                    f"on {mirror_branch}",
                )
                return duplicate, head_sha, None
            if target.uses_external_branch_repo and exc.status_code in {403, 401}:
                log(
                    "bot1",
                    f"GitCode MR create denied for {event.state_key} "
                    f"({target.branch_full_name} -> {target.full_name}): {exc}. "
                    f"Ensure branch token user can open MR to upstream, or add "
                    f"openJiuwen-bot as member on the branch repo.",
                )
                return (
                    None,
                    head_sha,
                    _branch_repo_mr_create_denied_result(
                        event=event,
                        head_sha=head_sha,
                        mirror_branch=mirror_branch,
                    ),
                )
            if not is_missing_mirror_branch_error(exc):
                raise
            log(
                "bot1",
                f"mirror branch {mirror_branch} not found during MR create for "
                f"{event.state_key}; pushing from GitHub and retrying",
            )
            head_sha, push_error = self._ensure_mirror_branch_pushed(
                event=event,
                target=target,
                mirror=mirror,
                mirror_branch=mirror_branch,
                head_sha=head_sha,
                force=True,
            )
            if push_error is not None:
                return None, head_sha, push_error
            mirror_fields["head_sha"] = head_sha
            try:
                return mirror.create_mirror_pr(**mirror_fields), head_sha, None
            except GitCodeAPIError as retry_exc:
                if is_missing_mirror_branch_error(retry_exc):
                    log(
                        "bot1",
                        f"mirror branch {mirror_branch} still missing after push for "
                        f"{event.state_key}: {retry_exc}",
                    )
                    return (
                        None,
                        head_sha,
                        ProcessResult(
                            action=event.action,
                            state_key=event.state_key,
                            skipped=True,
                            reason="mirror_branch_missing",
                            head_sha=head_sha,
                            mirror_branch=mirror_branch,
                        ),
                    )
                raise

    def enqueue_sync(self, event: PullRequestEvent) -> ProcessResult:
        """Record or refresh a PR in the pending queue (poll discovery)."""
        return self._handle_sync(event)

    def _handle_sync(self, event: PullRequestEvent) -> ProcessResult:
        """Phase 1: record webhook event only; enqueue for later mirror sync."""
        head_sha = normalize_sha(event.head_sha)
        mirror_branch = mirror_branch_name(event.github_pr, head_sha)

        if is_bot0_export_event(self._config, event):
            self._store.remove_pending_pr(event.state_key)
            log(
                "bot1",
                f"skip bot0 export PR {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot0_export_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        if is_bot4_sync_event(self._config, event):
            self._store.remove_pending_pr(event.state_key)
            log(
                "bot1",
                f"skip bot4 sync PR {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot4_sync_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        target = self._resolve_target(event)
        if target is None:
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="unmapped_github_repo",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        now = _utc_now()
        existing = self._store.get_pending_pr(event.state_key)
        blocked_sha = ""
        block_reason = ""
        if existing is not None:
            blocked_sha = str(existing.blocked_head_sha or "")
            block_reason = str(existing.mirror_block_reason or "")
            if blocked_sha and normalize_sha(head_sha) != normalize_sha(blocked_sha):
                blocked_sha = ""
                block_reason = ""
        pending = PendingPR(
            state_key=event.state_key,
            github_repo=event.github_repo,
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=normalize_sha(event.base_sha),
            pr_title=event.pr_title,
            pr_url=event.pr_url,
            pr_body=event.pr_body,
            github_user=event.github_user,
            last_action=event.action,
            queued_at=existing.queued_at if existing else now,
            updated_at=now,
            cla_guidance_posted=bool(existing.cla_guidance_posted) if existing else False,
            lfs_warning_posted=bool(existing.lfs_warning_posted) if existing else False,
            mirror_block_reason=block_reason,
            blocked_head_sha=blocked_sha,
            labels=tuple(event.labels),
        )
        self._store.add_pending_pr(pending)
        log(
            "bot1",
            f"queued {event.state_key} (github_pr={event.github_pr}, action={event.action})",
        )

        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=False,
            reason="queued",
            head_sha=head_sha,
            mirror_branch=mirror_branch,
        )

    def _check_mirror_readiness(self, event: PullRequestEvent) -> Optional[ProcessResult]:
        head_sha = normalize_sha(event.head_sha)
        mirror_branch = mirror_branch_name(event.github_pr, head_sha)
        owner, repo = _split_github_repo(event.github_repo)

        def _run(token: str) -> dict:
            with GitHubPRGate(
                owner,
                repo,
                event.github_pr,
                token,
                timeout=self._config.github_api_timeout_seconds,
                skip_cla_check=self._config.skip_cla_check,
                skip_checks_gate=self._config.skip_checks_gate,
            ) as gate:
                return gate.is_ready_for_mirror()

        try:
            readiness = call_github_with_retry(
                self._config,
                _run,
                log_label=f"github gate {event.state_key}",
                github_repo=event.github_repo,
            )
        except Exception as exc:
            log("bot1", f"github gate error for {event.state_key}: {exc}")
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="github_api_transient",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        if readiness["ready"]:
            return None
        reason = str(readiness["reason"])
        log("bot1", f"Skip mirror: {reason}")
        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=True,
            reason=reason,
            head_sha=head_sha,
            mirror_branch=mirror_branch,
        )

    def execute_sync(self, event: PullRequestEvent) -> ProcessResult:
        """Run git push + GitCode MR creation (phase 2 worker)."""
        return self._execute_sync(event)

    def _execute_sync(self, event: PullRequestEvent) -> ProcessResult:
        head_sha = normalize_sha(event.head_sha)
        base_sha = normalize_sha(event.base_sha)
        mirror_branch = mirror_branch_name(event.github_pr)

        if is_bot0_export_event(self._config, event):
            self._store.remove_pending_pr(event.state_key)
            log(
                "bot1",
                f"skip bot0 export PR mirror {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot0_export_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        if is_bot4_sync_event(self._config, event):
            self._store.remove_pending_pr(event.state_key)
            log(
                "bot1",
                f"skip bot4 sync PR mirror {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot4_sync_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        target = self._resolve_target(event)
        if target is None:
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="unmapped_github_repo",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        mirror = self._mirror_service(target)
        existing = self._store.get_sync(event.state_key)

        if (
            existing
            and existing.status == "active"
            and existing.gitcode_pr_number
            and normalize_sha(existing.last_head_sha or "") == head_sha
            and mirror.branch_points_to_sha(mirror_branch, head_sha)
            and mirror.is_mirror_pr_open(existing.gitcode_pr_number)
        ):
            mirror.update_mirror_pr(
                existing.gitcode_pr_number,
                mirror_branch=mirror_branch,
                github_pr=event.github_pr,
                head_repo=event.head_repo,
                head_ref=event.head_ref,
                head_sha=head_sha,
                base_repo=event.base_repo,
                base_ref=event.base_ref,
                base_sha=base_sha,
                github_pr_title=event.pr_title,
                github_pr_url=event.pr_url,
                github_user=event.github_user,
                github_pr_body=self._mirror_source_body(event),
            )
            mirror.sync_github_labels(existing.gitcode_pr_number, event.labels)
            self._ensure_pr_pair_visibility(
                github_repo=event.github_repo,
                github_pr=event.github_pr,
                gitcode_pr_number=existing.gitcode_pr_number,
                mirror=mirror,
                state_key=event.state_key,
                record=existing,
            )
            self._reconcile_issue_links_after_sync(existing)
            log(
                "bot1",
                f"already synced {event.state_key} @ {head_sha[:7]} on {mirror_branch} "
                f"— refreshed GitCode MR title/body metadata",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="already_synced",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
                gitcode_pr_number=existing.gitcode_pr_number,
            )

        if (
            existing
            and existing.gitcode_pr_number
            and not mirror.is_mirror_pr_open(existing.gitcode_pr_number)
        ):
            log(
                "bot1",
                f"mirror PR #{existing.gitcode_pr_number} for {event.state_key} "
                f"is no longer open — will recreate GitCode MR",
            )

        gate_skip = self._check_mirror_readiness(event)
        if gate_skip is not None:
            return gate_skip

        if target.uses_external_branch_repo:
            try:
                ensure_branch_repo_forked(
                    self._gitcode_branch(target),
                    mr_owner=target.gitcode_owner,
                    mr_repo=target.gitcode_repo,
                    branch_owner=target.branch_repo_owner,
                    branch_repo=target.branch_repo_name,
                )
            except BranchRepoForkDeferred as exc:
                log("bot1", f"defer sync for {event.state_key}: {exc}")
                return ProcessResult(
                    action=event.action,
                    state_key=event.state_key,
                    skipped=True,
                    reason="branch_repo_fork_rate_limited",
                    head_sha=head_sha,
                    mirror_branch=mirror_branch,
                )

        head_sha, push_error = self._ensure_mirror_branch_pushed(
            event=event,
            target=target,
            mirror=mirror,
            mirror_branch=mirror_branch,
            head_sha=head_sha,
        )
        if push_error is not None:
            return push_error

        existing_pr = mirror.resolve_open_mirror_pr(
            github_pr=event.github_pr,
            mirror_branch=mirror_branch,
            state_pr_number=existing.gitcode_pr_number if existing else None,
        )
        link_plan = self._plan_mirror_issue_links(
            event,
            target,
            extra_github_issues=existing.pending_github_issue_links if existing else None,
        )
        mirror_fields = dict(
            mirror_branch=mirror_branch,
            github_pr=event.github_pr,
            head_repo=event.head_repo,
            head_ref=event.head_ref,
            head_sha=head_sha,
            base_repo=event.base_repo,
            base_ref=event.base_ref,
            base_sha=base_sha,
            github_pr_title=event.pr_title,
            github_pr_url=event.pr_url,
            github_user=event.github_user,
            github_pr_body=self._mirror_source_body(event),
            linked_gitcode_issues=link_plan.gitcode_issue_numbers,
        )
        if existing_pr is not None:
            pr_number = existing_pr
            mirror.update_mirror_pr(pr_number, **mirror_fields)
            log("bot1", f"reusing mirror PR #{pr_number} on {mirror_branch}")
        else:
            pr_number, head_sha, create_error = self._create_mirror_pr_with_branch_retry(
                event=event,
                target=target,
                mirror=mirror,
                mirror_branch=mirror_branch,
                head_sha=head_sha,
                mirror_fields=mirror_fields,
            )
            if create_error is not None:
                return create_error
            assert pr_number is not None
            if existing and existing.gitcode_pr_number and existing.gitcode_pr_number != pr_number:
                log(
                    "bot1",
                    f"recreated mirror PR #{pr_number} "
                    f"(replaces closed #{existing.gitcode_pr_number}) "
                    f"for {event.state_key}",
                )

        mirror.mark_github_mirror_label(pr_number)
        mirror.sync_github_labels(pr_number, event.labels)
        pair_line_ok = self._ensure_pr_pair_visibility(
            github_repo=event.github_repo,
            github_pr=event.github_pr,
            gitcode_pr_number=pr_number,
            mirror=mirror,
            state_key=event.state_key,
        )

        ci_triggered = False
        if self._config.trigger_codearts_ci:
            ci_triggered = mirror.trigger_codearts_ci(pr_number)
        else:
            log(
                "bot1",
                "BOT1_TRIGGER_CODEARTS_CI=0 — skipping pulls.request_test; "
                "assuming CodeArts pipeline starts on mirror MR create",
            )

        snapshots = list(existing.snapshots) if existing else []
        if not any(normalize_sha(s.head_sha) == head_sha for s in snapshots):
            snapshots.append(
                MirrorSnapshot(
                    mirror_branch=mirror_branch,
                    head_sha=head_sha,
                    base_sha=base_sha,
                    gitcode_pr_number=pr_number,
                    synced_at=_utc_now(),
                )
            )
        max_snapshots = self._config.sync_snapshots_max
        if max_snapshots > 0 and len(snapshots) > max_snapshots:
            snapshots = snapshots[-max_snapshots:]

        record = MirrorSyncRecord(
            state_key=event.state_key,
            github_pr=event.github_pr,
            github_repo=event.github_repo,
            mirror_branch=mirror_branch,
            base_branch=event.base_branch,
            last_base_sha=base_sha,
            gitcode_owner=target.gitcode_owner,
            gitcode_repo=target.gitcode_repo,
            gitcode_pr_number=pr_number,
            last_head_sha=head_sha,
            last_sync_at=_utc_now(),
            ci_triggered_at=_utc_now(),
            status="active",
            snapshots=snapshots,
            bot2=existing.bot2 if existing else Bot2Fields(),
            pending_github_issue_links=list(
                existing.pending_github_issue_links if existing else []
            ),
            linked_gitcode_issues=list(existing.linked_gitcode_issues if existing else []),
            pair_line_ok=bool(pair_line_ok or (existing.pair_line_ok if existing else False)),
        )
        # Immediate reconcile so new mirrors get issue links without waiting for
        # the slower round-robin poller; poller still covers later edits.
        self._store.upsert_sync(record)
        self._reconcile_issue_links_after_sync(record)

        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=False,
            reason="synced",
            head_sha=head_sha,
            mirror_branch=mirror_branch,
            gitcode_pr_number=pr_number,
            ci_triggered=ci_triggered,
        )

    def _mirror_pr_merged_on_gitcode(
        self,
        mirror: GitCodeMirrorService,
        pr_number: int,
        *,
        deadline: float,
    ) -> bool:
        """Confirm a mirror MR of a merged GitHub PR is merged on GitCode.

        Waits for GitCode's own auto-merge, which fires when Bot0's base-branch
        push contains the MR's commits. Returns False when the MR is still open
        after the timeout, closed, or missing, so the caller closes it as before.
        """
        try:
            state = mirror.wait_until_merged(
                pr_number,
                timeout_seconds=deadline - time.monotonic(),
                interval_seconds=self._config.merged_verify_interval_seconds,
            )
        except Exception as exc:
            log("bot1", f"merged-state check failed for mirror PR #{pr_number}: {exc}")
            return False
        log("bot1", f"mirror PR #{pr_number} state on GitCode after GitHub merge: {state}")
        return state == "merged"

    def _handle_cleanup(self, event: PullRequestEvent) -> ProcessResult:
        self._store.remove_pending_pr(event.state_key)
        head_sha = normalize_sha(event.head_sha)
        mirror_branch = mirror_branch_name(event.github_pr)

        if is_bot0_export_event(self._config, event):
            log(
                "bot1",
                f"skip bot0 export PR cleanup {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot0_export_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        if is_bot4_sync_event(self._config, event):
            log(
                "bot1",
                f"skip bot4 sync PR cleanup {event.state_key} "
                f"(head={event.head_repo}:{event.head_ref})",
            )
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="bot4_sync_pr",
                head_sha=head_sha,
                mirror_branch=mirror_branch,
            )

        record = self._store.get_sync(event.state_key)
        target = self._resolve_target(event)
        if target is None and record:
            target = MirrorTarget(
                gitcode_owner=record.gitcode_owner,
                gitcode_repo=record.gitcode_repo,
            )
        if target is None:
            return ProcessResult(
                action=event.action,
                state_key=event.state_key,
                skipped=True,
                reason="unmapped_github_repo",
                head_sha=normalize_sha(event.head_sha),
                mirror_branch=mirror_branch_name(event.github_pr),
            )

        mirror = self._mirror_service(target)
        git_sync = self._git_syncer(event, target)

        pr_numbers: set[int] = set()
        branches: set[str] = {mirror_branch_name(event.github_pr)}

        if record:
            for snapshot in record.snapshots:
                branches.add(snapshot.mirror_branch)
                if snapshot.gitcode_pr_number is not None:
                    pr_numbers.add(snapshot.gitcode_pr_number)

        try:
            for pr_number, branch, _sha in mirror.list_open_mirror_prs(github_pr=event.github_pr):
                pr_numbers.add(pr_number)
                branches.add(branch)
        except Exception as exc:
            # GitCode scan failure (e.g. 429) must not skip cleanup entirely:
            # fall back to the state snapshots collected above so known mirror
            # MRs/branches still get closed.
            log(
                "bot1",
                f"open mirror PR scan failed for {event.state_key}; "
                f"cleaning state snapshots only: {exc}",
            )

        closed: list[int] = []
        merged: list[int] = []
        # One shared budget so several leftover mirror MRs cannot stack timeouts.
        verify_deadline = time.monotonic() + self._config.merged_verify_timeout_seconds
        for pr_number in sorted(pr_numbers):
            if event.merged and self._mirror_pr_merged_on_gitcode(
                mirror, pr_number, deadline=verify_deadline
            ):
                merged.append(pr_number)
                continue
            try:
                mirror.close_mirror_pr(pr_number)
                closed.append(pr_number)
            except Exception as exc:
                log("bot1", f"mirror PR close warning for #{pr_number}: {exc}")
        if merged:
            log(
                "bot1",
                f"mirror PRs {merged} for {event.state_key} already merged on GitCode; left as merged",
            )
        if closed:
            log(
                "bot1",
                f"closed mirror PRs {closed} for {event.state_key}",
            )
            if event.merged:
                log(
                    "bot1",
                    f"WARNING: GitHub PR {event.state_key} was merged but mirror PRs {closed} "
                    f"were not merged on GitCode after "
                    f"{self._config.merged_verify_timeout_seconds:g}s; closed instead "
                    f"(Bot0 base sync missing, or a squash/rebase merge)",
                )

        if not self._config.skip_git_sync:
            for branch in sorted(branches):
                try:
                    git_sync.delete_mirror_branch(branch)
                except Exception as exc:
                    log("bot1", f"branch cleanup warning for {branch}: {exc}")
        else:
            log("bot1", "BOT1_SKIP_GIT_SYNC=1 — skipped branch delete")

        latest_branch = record.mirror_branch if record else mirror_branch_name(event.github_pr)
        if record:
            record.status = "cleaned"
            record.last_sync_at = _utc_now()
            self._store.upsert_sync(record)
        else:
            self._store.upsert_sync(
                MirrorSyncRecord(
                    state_key=event.state_key,
                    github_pr=event.github_pr,
                    github_repo=event.github_repo,
                    mirror_branch=latest_branch,
                    base_branch=event.base_branch,
                    gitcode_owner=target.gitcode_owner,
                    gitcode_repo=target.gitcode_repo,
                    status="cleaned",
                    last_sync_at=_utc_now(),
                )
            )

        return ProcessResult(
            action=event.action,
            state_key=event.state_key,
            skipped=False,
            reason="cleaned",
            head_sha=normalize_sha(event.head_sha),
            mirror_branch=latest_branch,
            gitcode_pr_number=record.gitcode_pr_number if record else None,
        )
