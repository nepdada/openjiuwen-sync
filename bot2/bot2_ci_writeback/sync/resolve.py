"""Reconcile discussion resolved state between GitCode and GitHub.

Forward (poll/reconcile): GitCode discussion resolved → GitHub review thread.
Reverse (webhook): GitHub ``pull_request_review_thread`` → GitCode discussion.
"""

from __future__ import annotations

from typing import Any, Optional, Protocol

from bot2_ci_writeback.models.writeback import ProcessOutcome
from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.writeback.gitcode_discussion_reply import (
    find_discussion_id_for_note,
    list_mr_discussions,
    set_mr_discussion_resolved,
)
from bot2_ci_writeback.writeback.github_client import GitHubWritebackClient
from shared.logging.console import log


class _GitCodeRequestClient(Protocol):
    base_url: str

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, object]] = None,
        json: Any = None,
    ) -> Any:
        ...


def discussion_resolved_flag(discussion: dict[str, Any]) -> Optional[bool]:
    if "resolved" in discussion:
        return bool(discussion.get("resolved"))
    notes = discussion.get("notes")
    if not isinstance(notes, list):
        return None
    for note in notes:
        if not isinstance(note, dict):
            continue
        if note.get("resolvable"):
            return bool(note.get("resolved"))
    return None


def root_note_id(discussion: dict[str, Any]) -> str:
    notes = discussion.get("notes")
    if not isinstance(notes, list) or not notes:
        return ""
    first = notes[0]
    if not isinstance(first, dict):
        return ""
    return str(first.get("id") or "").strip()


class DiscussionResolveSync:
    def __init__(
        self,
        store: StateStore,
        github: GitHubWritebackClient,
        gitcode: _GitCodeRequestClient,
        *,
        max_discussion_pages: int = 0,
    ) -> None:
        self._store = store
        self._github = github
        self._gitcode = gitcode
        self._max_discussion_pages = max(0, int(max_discussion_pages))

    def _github_comment_for_note(
        self, sync_key: str, note_id: str
    ) -> Optional[int]:
        if not note_id:
            return None
        return self._store.find_github_id_for_gitcode_comment(sync_key, note_id)

    def _is_review_comment(self, sync_key: str, gitcode_note_id: str) -> bool:
        return self._store.is_github_review_comment(sync_key, gitcode_note_id)

    def _thread_id(
        self,
        *,
        sync_key: str,
        github_repo: str,
        github_pr: int,
        github_comment_id: int,
    ) -> Optional[str]:
        cached = self._store.get_github_review_thread_id(sync_key, github_comment_id)
        if cached:
            return cached
        thread_id = self._github.find_review_thread_id_for_comment(
            github_repo, github_pr, github_comment_id
        )
        if thread_id:
            self._store.set_github_review_thread_id(
                sync_key, github_comment_id, thread_id
            )
        return thread_id

    def _discussion_id_for_note(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        note_id: str,
    ) -> Optional[str]:
        try:
            discussions = list_mr_discussions(
                self._gitcode,
                owner=gitcode_owner,
                repo=gitcode_repo,
                mr=gitcode_pr,
                max_pages=(
                    self._max_discussion_pages
                    if self._max_discussion_pages > 0
                    else None
                ),
            )
        except Exception as exc:
            log(
                "bot2",
                f"reverse resolve list discussions failed "
                f"{gitcode_owner}/{gitcode_repo}!{gitcode_pr}: {exc}",
            )
            return None
        return find_discussion_id_for_note(discussions, note_id)

    def apply_github_resolve_to_gitcode(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_repo: str,
        github_pr: int,
        github_comment_id: int,
        resolved: bool,
        thread_id: str = "",
    ) -> ProcessOutcome:
        """Push one GitHub review-thread resolve/unresolve onto GitCode."""
        if thread_id:
            self._store.set_github_review_thread_id(
                sync_key, github_comment_id, thread_id
            )
        note_id = self._store.find_gitcode_id_for_github_comment(
            sync_key, github_comment_id
        )
        if not note_id:
            return ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha="",
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                skipped=True,
                reason=f"reverse_resolve_no_mapping:{github_comment_id}",
            )
        discussion_id = self._discussion_id_for_note(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            note_id=str(note_id),
        )
        if not discussion_id:
            return ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha="",
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                skipped=True,
                reason=f"reverse_resolve_no_discussion:{note_id}",
            )
        previous = self._store.get_discussion_resolved(sync_key, discussion_id)
        if previous is not None and previous == resolved:
            return ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha="",
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                skipped=True,
                reason="reverse_resolve_already_synced",
            )
        try:
            set_mr_discussion_resolved(
                self._gitcode,
                owner=gitcode_owner,
                repo=gitcode_repo,
                mr=gitcode_pr,
                discussion_id=discussion_id,
                resolved=resolved,
            )
        except Exception as exc:
            log(
                "bot2",
                f"reverse resolve failed {github_repo}#{github_pr} "
                f"comment={github_comment_id} discussion={discussion_id}: {exc}",
            )
            return ProcessOutcome(
                github_repo=github_repo,
                github_pr=github_pr,
                head_sha="",
                gitcode_pr_number=gitcode_pr,
                ci_status="",
                skipped=True,
                reason=f"reverse_resolve_error:{exc}",
            )
        self._store.set_discussion_resolved(sync_key, discussion_id, resolved)
        action = "resolved" if resolved else "unresolved"
        log(
            "bot2",
            f"reverse resolve sync {action} github_comment={github_comment_id} "
            f"gitcode_note={note_id} discussion={discussion_id}",
        )
        return ProcessOutcome(
            github_repo=github_repo,
            github_pr=github_pr,
            head_sha="",
            gitcode_pr_number=gitcode_pr,
            ci_status="",
            writeback_ok=True,
            reason=f"reverse_resolve_{action}",
        )

    def sync_pr(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_repo: str,
        github_pr: int,
        head_sha: str = "",
        discussions: Optional[list[dict[str, Any]]] = None,
    ) -> list[ProcessOutcome]:
        if not github_repo or not github_pr:
            return []
        items = discussions
        if items is None:
            try:
                items = list_mr_discussions(
                    self._gitcode,
                    owner=gitcode_owner,
                    repo=gitcode_repo,
                    mr=gitcode_pr,
                    max_pages=(
                        self._max_discussion_pages
                        if self._max_discussion_pages > 0
                        else None
                    ),
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"resolve sync list discussions failed "
                    f"{gitcode_owner}/{gitcode_repo}!{gitcode_pr}: {exc}",
                )
                return [
                    ProcessOutcome(
                        github_repo=github_repo,
                        github_pr=github_pr,
                        head_sha=head_sha,
                        gitcode_pr_number=gitcode_pr,
                        ci_status="",
                        skipped=True,
                        reason=f"resolve_list_failed:{exc}",
                    )
                ]

        outcomes: list[ProcessOutcome] = []
        for discussion in items:
            if not isinstance(discussion, dict):
                continue
            resolved = discussion_resolved_flag(discussion)
            if resolved is None:
                continue
            discussion_id = str(discussion.get("id") or "").strip()
            note_id = root_note_id(discussion)
            if not discussion_id or not note_id:
                continue
            if not self._is_review_comment(sync_key, note_id):
                continue
            github_comment_id = self._github_comment_for_note(sync_key, note_id)
            if github_comment_id is None:
                continue
            previous = self._store.get_discussion_resolved(sync_key, discussion_id)
            if previous is not None and previous == resolved:
                continue
            # First sight unresolved: just baseline (common right after reverse sync).
            # First sight already-resolved: push once so pre-reconcile resolves are not lost.
            if previous is None and not resolved:
                self._store.set_discussion_resolved(sync_key, discussion_id, False)
                continue
            try:
                thread_id = self._thread_id(
                    sync_key=sync_key,
                    github_repo=github_repo,
                    github_pr=github_pr,
                    github_comment_id=github_comment_id,
                )
                if not thread_id:
                    outcomes.append(
                        ProcessOutcome(
                            github_repo=github_repo,
                            github_pr=github_pr,
                            head_sha=head_sha,
                            gitcode_pr_number=gitcode_pr,
                            ci_status="",
                            skipped=True,
                            reason=f"resolve_no_thread:{github_comment_id}",
                        )
                    )
                    continue
                self._github.set_review_thread_resolved(thread_id, resolved=resolved)
                self._store.set_discussion_resolved(sync_key, discussion_id, resolved)
                action = "resolved" if resolved else "unresolved"
                log(
                    "bot2",
                    f"resolve sync {action} github_comment={github_comment_id} "
                    f"thread={thread_id} gitcode_note={note_id}",
                )
                outcomes.append(
                    ProcessOutcome(
                        github_repo=github_repo,
                        github_pr=github_pr,
                        head_sha=head_sha,
                        gitcode_pr_number=gitcode_pr,
                        ci_status="",
                        writeback_ok=True,
                        reason=f"resolve_{action}",
                    )
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"resolve sync failed {github_repo}#{github_pr} "
                    f"comment={github_comment_id}: {exc}",
                )
                outcomes.append(
                    ProcessOutcome(
                        github_repo=github_repo,
                        github_pr=github_pr,
                        head_sha=head_sha,
                        gitcode_pr_number=gitcode_pr,
                        ci_status="",
                        skipped=True,
                        reason=f"resolve_error:{exc}",
                    )
                )
        return outcomes
