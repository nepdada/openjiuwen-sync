"""Bot4 bidirectional issue-link reconcile orchestration.

Mirrors Bot1's ``PREventHandler.reconcile_issue_links`` conceptually: read
GitHub PR body + GraphQL native issues (upstream, via the GitHub App client)
and GitCode MR body + native issue links, build a ``SideLinkObservation`` for
each side, plan desired pairs via the shared planner, and materialize the
neutral fenced Related Issues block on both platforms.

Errors are swallowed — logged as warnings and never raised into callers —
so a reconcile failure can never break Bot4's PR sync flow. On failure the
previous mapping is returned; on partial success only the successful side's
write is reflected in the persisted mapping (matching Bot1's discipline).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from gitcode_api import GitCode

from bot4_pr_sync.bot3_registry import (
    lookup_gitcode_issue_by_github,
    lookup_github_issue_by_gitcode,
)
from bot4_pr_sync.github_client import GitHubSyncClient
from bot4_pr_sync.issue_link_io import (
    ensure_gitcode_pr_pair_line,
    ensure_gitcode_related_issues_block,
    ensure_github_pr_pair_line,
    ensure_github_related_issues_block,
    list_gitcode_linked_issue_numbers,
    read_gitcode_mr_body,
    read_github_native_closing_issues,
    read_github_pr_body,
)
from bot4_pr_sync.state import (
    IssueLinkTombstone,
    PendingIssueLink,
    PrMapping,
    StateStore,
)
from shared.issue_links import (
    SideLinkObservation,
    body_has_managed_related_issues_fence,
    parse_github_related_issue_numbers,
    parse_gitcode_related_issue_numbers,
    plan_issue_link_reconcile,
    related_issues_block_hash,
)
from shared.issue_links.legacy_lines import (
    list_legacy_bot1_github_issue_numbers,
    list_legacy_bot1_gitcode_issue_numbers,
)
from shared.issue_links.models import IssueLinkTombstone as SharedTombstone
from shared.issue_links.models import PendingIssueLink as SharedPending
from shared.logging.console import log

__all__ = ["IssueLinkReconciler"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _split_gitcode_repo(full_name: str) -> tuple[str, str]:
    if "/" not in full_name:
        raise ValueError(f"invalid gitcode_repo: {full_name}")
    owner, repo = full_name.split("/", 1)
    return owner, repo


def _to_shared_tombstone(raw: dict) -> SharedTombstone:
    return SharedTombstone(
        github_issue=int(raw["github_issue"]),
        gitcode_issue=int(raw["gitcode_issue"]),
        removed_by=str(raw["removed_by"]),
        removed_at=str(raw.get("removed_at") or ""),
        reason=str(raw.get("reason") or ""),
    )


def _from_shared_tombstone(tombstone: SharedTombstone) -> dict:
    return IssueLinkTombstone(
        github_issue=tombstone.github_issue,
        gitcode_issue=tombstone.gitcode_issue,
        removed_by=tombstone.removed_by,
        removed_at=tombstone.removed_at,
        reason=tombstone.reason,
    ).to_dict()


def _from_shared_pending(pending: SharedPending) -> dict:
    return PendingIssueLink(
        side=pending.side,
        issue=pending.issue,
        reason=pending.reason,
        first_seen_at=pending.first_seen_at,
        last_attempt_at=pending.last_attempt_at,
        attempts=pending.attempts,
    ).to_dict()


class IssueLinkReconciler:
    """Plan and materialize one symmetric issue-link state on a Bot4 mapping's PR/MR pair."""

    def __init__(
        self,
        *,
        github: GitHubSyncClient,
        gitcode: GitCode,
        store: StateStore,
        bot3_state_file: Optional[Path] = None,
    ) -> None:
        self._github = github
        self._gitcode = gitcode
        self._store = store
        self._bot3_state_file = bot3_state_file

    def reconcile(self, mapping: PrMapping) -> PrMapping:
        if not mapping.github_repo or mapping.github_pr <= 0 or not mapping.gitcode_repo:
            return mapping
        if not mapping.is_active:
            return mapping
        try:
            # Stale open mappings after GH merge/close: tombstone (keep github_pr
            # for body rewrite) so the poller stops queueing them.
            try:
                pr_state = self._github.get_pr_state(
                    mapping.github_repo, mapping.github_pr
                )
            except Exception:  # noqa: BLE001 - fall through to normal reconcile
                pr_state = None
            state = str(pr_state or "").strip().lower()
            if state in {"closed", "merged"}:
                tombstoned = self._store.tombstone_mapping(
                    mapping.gitcode_repo, mapping.gitcode_mr
                )
                if tombstoned:
                    log(
                        "bot4",
                        f"issue-link: tombstoned mapping {mapping.gitcode_repo}#"
                        f"{mapping.gitcode_mr} github={mapping.github_repo}#"
                        f"{mapping.github_pr} state={state}",
                    )
                return mapping
            return self._reconcile(mapping)
        except Exception as exc:  # noqa: BLE001 - never break PR sync
            log(
                "bot4",
                f"issue-link reconcile warning for "
                f"{mapping.gitcode_repo}#{mapping.gitcode_mr}: {exc}",
            )
            return mapping

    def _reconcile(self, mapping: PrMapping) -> PrMapping:
        gitcode_owner, gitcode_repo = _split_gitcode_repo(mapping.gitcode_repo)

        github_body = read_github_pr_body(self._github, mapping.github_repo, mapping.github_pr)
        # GraphQL-only: body ``Fixes #N`` must not mask a GitHub UI unlink.
        github_native_or_none = read_github_native_closing_issues(
            self._github, mapping.github_repo, mapping.github_pr
        )
        github_native_ok = github_native_or_none is not None
        github_native = list(github_native_or_none or [])

        gitcode_native = list_gitcode_linked_issue_numbers(
            self._gitcode,
            owner=gitcode_owner,
            repo=gitcode_repo,
            pr_number=mapping.gitcode_mr,
        )
        gitcode_body = read_gitcode_mr_body(
            self._gitcode, owner=gitcode_owner, repo=gitcode_repo, pr_number=mapping.gitcode_mr
        )

        github_managed_issues = parse_github_related_issue_numbers(github_body)
        gitcode_managed_issues = parse_gitcode_related_issue_numbers(gitcode_body)

        github_observation = SideLinkObservation(
            native_github_issues=list(github_native),
            managed_issues=github_managed_issues,
            managed_block_hash=(
                related_issues_block_hash(github_body)
                if body_has_managed_related_issues_fence(github_body)
                else None
            ),
            legacy_github_issues=list_legacy_bot1_github_issue_numbers(github_body),
        )
        gitcode_observation = SideLinkObservation(
            native_gitcode_issues=list(gitcode_native),
            managed_issues=gitcode_managed_issues,
            managed_block_hash=(
                related_issues_block_hash(gitcode_body)
                if body_has_managed_related_issues_fence(gitcode_body)
                else None
            ),
            legacy_gitcode_issues=list_legacy_bot1_gitcode_issue_numbers(
                gitcode_body, owner=gitcode_owner, repo=gitcode_repo
            ),
        )

        def _lookup_from_github(issue: int) -> Optional[tuple[str, int]]:
            if self._bot3_state_file is None:
                return None
            found = lookup_gitcode_issue_by_github(
                self._bot3_state_file,
                github_repo=mapping.github_repo,
                github_issue_number=issue,
            )
            if found is None:
                return None
            return found.gitcode_repo, found.gitcode_issue_number

        def _lookup_from_gitcode(issue: int) -> Optional[tuple[str, int]]:
            if self._bot3_state_file is None:
                return None
            found = lookup_github_issue_by_gitcode(
                self._bot3_state_file,
                gitcode_repo=mapping.gitcode_repo,
                gitcode_issue_number=issue,
            )
            if found is None:
                return None
            return found.github_repo, found.github_issue_number

        shared_tombstones = [_to_shared_tombstone(t) for t in mapping.tombstones]
        plan = plan_issue_link_reconcile(
            known_pairs=list(mapping.known_pairs),
            tombstones=shared_tombstones,
            github=github_observation,
            gitcode=gitcode_observation,
            last_github_managed_hash=mapping.github_managed_block_hash or None,
            last_gitcode_managed_hash=mapping.gitcode_managed_block_hash or None,
            lookup_from_github=_lookup_from_github,
            lookup_from_gitcode=_lookup_from_gitcode,
            preferred_github_repo=mapping.github_repo,
            preferred_gitcode_repo=mapping.gitcode_repo,
            now_iso=_utc_now(),
            prev_github_native_issues=list(mapping.last_github_native_issues),
            github_native_observation_ok=github_native_ok,
        )

        github_ok = False
        gitcode_ok = False

        try:
            github_result = ensure_github_related_issues_block(
                self._github,
                github_repo=mapping.github_repo,
                github_pr=mapping.github_pr,
                pairs=plan.desired_pairs,
                gitcode_owner=gitcode_owner,
                gitcode_repo=gitcode_repo,
            )
            if github_result is not None:
                written, block_hash = github_result
                github_ok = written == plan.desired_pairs
                if github_ok:
                    mapping.github_managed_block_hash = block_hash or ""
        except Exception as exc:  # noqa: BLE001 - materialize failure must not abort reconcile
            log(
                "bot4",
                f"github issue-link materialize warning for "
                f"{mapping.gitcode_repo}!{mapping.gitcode_mr}: {exc}",
            )

        try:
            gitcode_result = ensure_gitcode_related_issues_block(
                self._gitcode,
                owner=gitcode_owner,
                repo=gitcode_repo,
                pr_number=mapping.gitcode_mr,
                pairs=plan.desired_pairs,
                github_repo=mapping.github_repo,
            )
            if gitcode_result is not None:
                written, block_hash = gitcode_result
                gitcode_ok = written == plan.desired_pairs
                if gitcode_ok:
                    mapping.gitcode_managed_block_hash = block_hash or ""
        except Exception as exc:  # noqa: BLE001 - materialize failure must not abort reconcile
            log(
                "bot4",
                f"gitcode issue-link materialize warning for "
                f"{mapping.gitcode_repo}!{mapping.gitcode_mr}: {exc}",
            )

        if github_ok and gitcode_ok:
            mapping.known_pairs = list(plan.desired_pairs)
        mapping.tombstones = [_from_shared_tombstone(t) for t in plan.tombstones]
        mapping.pending_issue_links = [_from_shared_pending(p) for p in plan.pending]
        if github_native_ok:
            mapping.last_github_native_issues = list(github_native)

        # Poller path: backfill visible Paired line on historical active mappings.
        try:
            ensure_github_pr_pair_line(
                self._github,
                github_repo=mapping.github_repo,
                github_pr=mapping.github_pr,
                gitcode_mr=mapping.gitcode_mr,
            )
        except Exception as exc:  # noqa: BLE001
            log(
                "bot4",
                f"github pair line warning for "
                f"{mapping.github_repo}#{mapping.github_pr}: {exc}",
            )
        try:
            ensure_gitcode_pr_pair_line(
                self._gitcode,
                owner=gitcode_owner,
                repo=gitcode_repo,
                pr_number=mapping.gitcode_mr,
                github_pr=mapping.github_pr,
                gitcode_mr=mapping.gitcode_mr,
            )
        except Exception as exc:  # noqa: BLE001
            log(
                "bot4",
                f"gitcode pair line warning for "
                f"{mapping.gitcode_repo}!{mapping.gitcode_mr}: {exc}",
            )

        return self._store.upsert_mapping(mapping)
