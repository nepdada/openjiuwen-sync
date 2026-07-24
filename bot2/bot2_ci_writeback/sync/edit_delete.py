"""Bidirectional comment edit/delete with LWW + body-hash echo suppression."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol

from bot2_ci_writeback.state.store import StateStore
from bot2_ci_writeback.sync.comment_hash import hash_comment_body
from bot2_ci_writeback.sync.issue_links import (
    Bot1PrIndex,
    Bot3IssueIndex,
    Bot4MetaPrResolver,
    Bot4PrIndex,
    format_github_forward_comment,
)
from bot2_ci_writeback.writeback.github_comment_format import (
    format_github_to_gitcode_comment,
    strip_reverse_github_wrapper,
)
from bot2_ci_writeback.writeback.gitcode_writeback import GitCodeWritebackService
from shared.gitcode_comments.format import strip_forward_writeback_wrapper
from shared.logging.console import log


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _GitHubEditClient(Protocol):
    def update_issue_comment(self, github_repo: str, github_comment_id: int, body: str) -> None: ...

    def update_pull_review_comment(
        self, github_repo: str, github_comment_id: int, body: str
    ) -> None: ...

    def delete_issue_comment_in_repo(self, github_repo: str, github_comment_id: int) -> None: ...

    def delete_pull_review_comment(self, github_repo: str, github_comment_id: int) -> None: ...


@dataclass(frozen=True)
class EditDeleteResult:
    ok: bool
    skipped: bool = False
    reason: str = ""


class CommentEditDeleteSync:
    def __init__(
        self,
        store: StateStore,
        *,
        github: _GitHubEditClient,
        gitcode_writeback: GitCodeWritebackService,
        issue_index: Optional[Bot3IssueIndex] = None,
        pr_index: Optional[Bot1PrIndex] = None,
        bot4_pr_index: Optional[Bot4PrIndex] = None,
        bot4_meta_resolver: Optional[Bot4MetaPrResolver] = None,
    ) -> None:
        self._store = store
        self._github = github
        self._gitcode = gitcode_writeback
        self._issue_index = issue_index
        self._pr_index = pr_index
        self._bot4_pr_index = bot4_pr_index
        self._bot4_meta_resolver = bot4_meta_resolver

    def apply_github_edit_to_gitcode(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_comment_id: int,
        author: str,
        body: str,
        github_repo: str = "",
    ) -> EditDeleteResult:
        gc_id = self._store.find_gitcode_id_for_github_comment(sync_key, github_comment_id)
        if not gc_id:
            return EditDeleteResult(ok=False, skipped=True, reason="unmapped")

        meta = self._store.get_comment_sync_meta(sync_key, "gh", github_comment_id)
        inbound_hash = hash_comment_body(body)
        # Echo of our own GitCode→GitHub write: webhook carries the exact body we posted.
        if (
            meta
            and meta.get("last_write_source") == "gitcode"
            and meta.get("body_hash") == inbound_hash
        ):
            return EditDeleteResult(ok=True, skipped=True, reason="echo")

        originated_from_github = (
            self._store.get_gitcode_comment_id_from_github(sync_key, github_comment_id) is not None
        )
        if originated_from_github:
            outbound = format_github_to_gitcode_comment(
                author=author,
                body=body,
                github_repo=github_repo,
                issue_index=self._issue_index,
                pr_index=self._pr_index,
                bot4_pr_index=self._bot4_pr_index,
                bot4_meta_resolver=self._bot4_meta_resolver,
            )
        else:
            # Forward-mirrored GitCode-native comment: restore plain body, never reverse-wrap.
            outbound = strip_forward_writeback_wrapper(body)

        outbound_hash = hash_comment_body(outbound)
        if meta and meta.get("body_hash") == outbound_hash:
            return EditDeleteResult(ok=True, skipped=True, reason="echo")
        if not outbound.strip():
            return EditDeleteResult(ok=False, skipped=True, reason="empty_body")

        resolved = self._gitcode.update_pull_comment(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            comment_id=gc_id,
            body=outbound,
        )
        if resolved != gc_id:
            self._store.remap_gitcode_id_from_github(
                sync_key,
                github_comment_id=github_comment_id,
                old_gitcode_comment_id=gc_id,
                new_gitcode_comment_id=resolved,
            )
            gc_id = resolved
        kind = (
            "review"
            if self._store.is_gitcode_review_comment_from_github(sync_key, github_comment_id)
            else "issue"
        )
        # Store inbound GitHub body hash so a re-delivered webhook echoes correctly.
        self._store.set_comment_sync_meta(
            sync_key,
            gitcode_comment_id=gc_id,
            github_comment_id=github_comment_id,
            body_hash=inbound_hash,
            last_write_source="github",
            last_write_at=_utc_now(),
            kind=kind,
        )
        log("bot2", f"edit sync gh→gc {sync_key} gh={github_comment_id} gc={gc_id}")
        return EditDeleteResult(ok=True)

    def apply_github_delete_to_gitcode(
        self,
        *,
        sync_key: str,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        github_comment_id: int,
    ) -> EditDeleteResult:
        gc_id = self._store.find_gitcode_id_for_github_comment(sync_key, github_comment_id)
        if not gc_id:
            return EditDeleteResult(ok=False, skipped=True, reason="unmapped")
        try:
            resolved = self._gitcode.delete_pull_comment(
                gitcode_owner=gitcode_owner,
                gitcode_repo=gitcode_repo,
                gitcode_pr=gitcode_pr,
                comment_id=gc_id,
            )
            if isinstance(resolved, str) and resolved.strip():
                gc_id = resolved.strip()
        except Exception as exc:
            log("bot2", f"gitcode delete failed gc={gc_id}: {exc}")
        self._store.clear_comment_pair(
            sync_key, gitcode_comment_id=gc_id, github_comment_id=github_comment_id
        )
        log("bot2", f"delete sync gh→gc {sync_key} gh={github_comment_id} gc={gc_id}")
        return EditDeleteResult(ok=True)

    def apply_gitcode_edit_to_github(
        self,
        *,
        sync_key: str,
        github_repo: str,
        github_pr: int,
        gitcode_comment_id: str,
        body: str,
        head_sha: str = "",
        stale: bool = False,
    ) -> EditDeleteResult:
        gh_id = self._store.find_github_id_for_gitcode_comment(sync_key, gitcode_comment_id)
        if gh_id is None:
            return EditDeleteResult(ok=False, skipped=True, reason="unmapped")

        originated_from_github = (
            self._store.get_gitcode_comment_id_from_github(sync_key, gh_id)
            == str(gitcode_comment_id)
        )
        if originated_from_github:
            outbound = strip_reverse_github_wrapper(body)
        else:
            outbound = format_github_forward_comment(
                head_sha=head_sha or "unknown",
                body=body,
                stale=stale,
                github_repo=github_repo,
                issue_index=self._issue_index,
                pr_index=self._pr_index,
                bot4_pr_index=self._bot4_pr_index,
                bot4_meta_resolver=self._bot4_meta_resolver,
            )
        outbound_hash = hash_comment_body(outbound)
        meta = self._store.get_comment_sync_meta(sync_key, "gc", gitcode_comment_id)
        if meta and meta.get("body_hash") == outbound_hash:
            return EditDeleteResult(ok=True, skipped=True, reason="echo")

        is_review = self._store.is_github_review_comment(
            sync_key, gitcode_comment_id
        ) or (
            originated_from_github
            and self._store.is_gitcode_review_comment_from_github(sync_key, gh_id)
        )
        if is_review:
            self._github.update_pull_review_comment(github_repo, int(gh_id), outbound)
            kind = "review"
        else:
            self._github.update_issue_comment(github_repo, int(gh_id), outbound)
            kind = "issue"
        self._store.set_comment_sync_meta(
            sync_key,
            gitcode_comment_id=str(gitcode_comment_id),
            github_comment_id=int(gh_id),
            body_hash=outbound_hash,
            last_write_source="gitcode",
            last_write_at=_utc_now(),
            kind=kind,
        )
        log(
            "bot2",
            f"edit sync gc→gh {github_repo}#{github_pr} gc={gitcode_comment_id} gh={gh_id}",
        )
        return EditDeleteResult(ok=True)

    def apply_gitcode_delete_to_github(
        self,
        *,
        sync_key: str,
        github_repo: str,
        gitcode_comment_id: str,
    ) -> EditDeleteResult:
        gh_id = self._store.find_github_id_for_gitcode_comment(sync_key, gitcode_comment_id)
        if gh_id is None:
            return EditDeleteResult(ok=False, skipped=True, reason="unmapped")

        originated_from_github = (
            self._store.get_gitcode_comment_id_from_github(sync_key, gh_id)
            == str(gitcode_comment_id)
        )
        is_review = self._store.is_github_review_comment(
            sync_key, gitcode_comment_id
        ) or (
            originated_from_github
            and self._store.is_gitcode_review_comment_from_github(sync_key, gh_id)
        )
        try:
            if is_review:
                self._github.delete_pull_review_comment(github_repo, int(gh_id))
            else:
                self._github.delete_issue_comment_in_repo(github_repo, int(gh_id))
        except Exception as exc:
            log("bot2", f"github delete failed gh={gh_id}: {exc}")
        self._store.clear_comment_pair(
            sync_key,
            gitcode_comment_id=str(gitcode_comment_id),
            github_comment_id=int(gh_id),
        )
        log(
            "bot2",
            f"delete sync gc→gh {github_repo} gc={gitcode_comment_id} gh={gh_id}",
        )
        return EditDeleteResult(ok=True)
