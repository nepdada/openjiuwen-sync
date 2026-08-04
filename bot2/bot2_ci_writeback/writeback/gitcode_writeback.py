"""Post GitHub-originated comments onto GitCode MRs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from bot2_ci_writeback.models.reverse import GitHubPRComment, ReverseWritebackResult
from bot2_ci_writeback.sync.issue_links import Bot1PrIndex, Bot3IssueIndex, Bot4MetaPrResolver, Bot4PrIndex
from bot2_ci_writeback.writeback.gitcode_discussion_reply import (
    extract_created_comment_note_id,
    is_numeric_note_id,
    resolve_note_id_for_comment_ref,
)
from bot2_ci_writeback.writeback.github_comment_format import format_github_to_gitcode_comment
from shared.gitcode_comments.rules import is_bare_ci_pipeline_comment
from shared.logging.console import log

ReplyPoster = Callable[[str, str, int, str, str], str]


class _CommentResponse(Protocol):
    id: Any


class _PullsResource(Protocol):
    def create_comment(
        self,
        *,
        number: int,
        body: str,
        owner: str,
        repo: str,
        commit_id: Optional[str] = None,
        path: Optional[str] = None,
        position: Optional[int] = None,
    ) -> _CommentResponse:
        ...

    def update_comment(
        self,
        *,
        comment_id: str | int,
        body: str,
        owner: str,
        repo: str,
    ) -> _CommentResponse:
        ...

    def delete_comment(self, *, comment_id: str | int, owner: str, repo: str) -> None:
        ...


class GitCodeCommentClient(Protocol):
    @property
    def pulls(self) -> _PullsResource:
        ...


@dataclass(frozen=True)
class ParentContext:
    gitcode_comment_id: Optional[str] = None
    author: str = ""
    summary: str = ""


class GitCodeWritebackService:
    """Write reverse-synced comments via GitCode pulls comments API.

    Note: GitCode mirror MRs are often **not** reachable as Issues, so we never
    use ``issues.create_comment`` (that yields ``Issue Not Found``). Conversation
    notes are ``POST .../pulls/{number}/comments`` with ``body`` only.

    Create/list responses often expose a discussion hash as ``id``; PATCH/DELETE
    require the numeric note id — see ``resolve_note_id_for_comment_ref``.
    """

    def __init__(
        self,
        client: GitCodeCommentClient,
        *,
        reply_poster: Optional[ReplyPoster] = None,
        issue_index: Optional[Bot3IssueIndex] = None,
        pr_index: Optional[Bot1PrIndex] = None,
        bot4_pr_index: Optional[Bot4PrIndex] = None,
        bot4_meta_resolver: Optional[Bot4MetaPrResolver] = None,
        github_repo: str = "",
        ci_pipeline_client: Optional[GitCodeCommentClient] = None,
    ) -> None:
        self._client = client
        self._ci_pipeline_client = ci_pipeline_client
        self._reply_poster = reply_poster
        self._issue_index = issue_index
        self._pr_index = pr_index
        self._bot4_pr_index = bot4_pr_index
        self._bot4_meta_resolver = bot4_meta_resolver
        self._github_repo = (github_repo or "").strip()

    def _client_for_body(self, body: str) -> GitCodeCommentClient:
        if self._ci_pipeline_client is not None and is_bare_ci_pipeline_comment(body):
            log(
                "bot2",
                "gitcode create_comment using CI-PIPELINE-TOKEN for bare "
                "ci-pipeline / ci-pipeline-enterprise",
            )
            return self._ci_pipeline_client
        return self._client

    def _build_body(
        self,
        comment: GitHubPRComment,
        *,
        parent: ParentContext,
        include_reply_meta: bool,
        include_location: bool,
    ) -> str:
        return format_github_to_gitcode_comment(
            author=comment.author,
            body=comment.body,
            reply_to_author=parent.author if include_reply_meta else "",
            reply_to_summary=parent.summary if include_reply_meta else "",
            path=comment.path if include_location and comment.is_review else "",
            line=comment.line if include_location and comment.is_review else 0,
            github_repo=self._github_repo,
            issue_index=self._issue_index,
            pr_index=self._pr_index,
            bot4_pr_index=self._bot4_pr_index,
            bot4_meta_resolver=self._bot4_meta_resolver,
        )

    def _normalize_note_id(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        comment_ref: str,
    ) -> str:
        if is_numeric_note_id(comment_ref):
            return str(comment_ref).strip()
        # Opaque unit-test ids without a request client stay as-is.
        if not hasattr(self._client, "request") or not hasattr(self._client, "base_url"):
            return str(comment_ref).strip()
        return resolve_note_id_for_comment_ref(
            self._client,  # type: ignore[arg-type]
            owner=gitcode_owner,
            repo=gitcode_repo,
            mr=gitcode_pr,
            comment_ref=comment_ref,
        )

    def _post_pull_comment(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        body: str,
        commit_id: Optional[str] = None,
        path: Optional[str] = None,
        position: Optional[int] = None,
    ) -> str:
        # Defense in depth: bare CI triggers must be exact one-line tokens.
        if is_bare_ci_pipeline_comment(body):
            lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
            body = lines[0] if lines else (body or "").strip()
        created = self._client_for_body(body).pulls.create_comment(
            number=gitcode_pr,
            body=body,
            owner=gitcode_owner,
            repo=gitcode_repo,
            commit_id=commit_id,
            path=path,
            position=position,
        )
        raw_id = extract_created_comment_note_id(created)
        return self._normalize_note_id(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            comment_ref=raw_id,
        )

    def update_pull_comment(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        comment_id: str,
        body: str,
    ) -> str:
        note_id = self._normalize_note_id(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            comment_ref=comment_id,
        )
        # Prefer raw PATCH: GitCode often returns an empty/null body on success, and
        # the SDK's update_comment → as_model(None) raises
        # ``TypeError: 'NoneType' object is not iterable`` after a successful write.
        if hasattr(self._client, "request") and hasattr(self._client, "_repo_path"):
            path = self._client._repo_path(  # type: ignore[attr-defined]
                "pulls",
                "comments",
                note_id,
                owner=gitcode_owner,
                repo=gitcode_repo,
            )
            self._client.request("PATCH", path, json={"body": body})  # type: ignore[attr-defined]
        else:
            try:
                self._client.pulls.update_comment(
                    comment_id=note_id,
                    body=body,
                    owner=gitcode_owner,
                    repo=gitcode_repo,
                )
            except TypeError as exc:
                if "NoneType" not in str(exc):
                    raise
                log(
                    "bot2",
                    f"gitcode update_comment empty response ignored "
                    f"{gitcode_owner}/{gitcode_repo} comment={note_id}",
                )
        return note_id

    def delete_pull_comment(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        comment_id: str,
    ) -> str:
        note_id = self._normalize_note_id(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            comment_ref=comment_id,
        )
        self._client.pulls.delete_comment(
            comment_id=note_id,
            owner=gitcode_owner,
            repo=gitcode_repo,
        )
        return note_id

    def post_conversation_comment(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        body: str,
    ) -> str:
        """Post a top-level PR conversation note (no path/position)."""
        return self._post_pull_comment(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            body=body,
        )

    def write_comment(
        self,
        *,
        gitcode_owner: str,
        gitcode_repo: str,
        gitcode_pr: int,
        comment: GitHubPRComment,
        parent: Optional[ParentContext] = None,
    ) -> ReverseWritebackResult:
        parent = parent or ParentContext()
        if not (comment.body or "").strip():
            return ReverseWritebackResult(
                github_comment_id=comment.comment_id,
                gitcode_comment_id="",
                comment_kind="",
                skipped=True,
                reason="empty_body",
            )

        wants_reply = comment.in_reply_to is not None or bool(parent.gitcode_comment_id)
        used_reply_fallback = False

        if wants_reply and parent.gitcode_comment_id and self._reply_poster is not None:
            # Thread is already on the review file/line — omit Location noise.
            body = self._build_body(
                comment, parent=parent, include_reply_meta=False, include_location=False
            )
            try:
                gitcode_id = self._reply_poster(
                    gitcode_owner,
                    gitcode_repo,
                    gitcode_pr,
                    parent.gitcode_comment_id,
                    body,
                )
                return ReverseWritebackResult(
                    github_comment_id=comment.comment_id,
                    gitcode_comment_id=str(gitcode_id),
                    # Preserve review-ness so GC→GH replies can use review in_reply_to.
                    comment_kind="review" if comment.is_review else "issue",
                    used_reply_fallback=False,
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"gitcode reply failed {gitcode_owner}/{gitcode_repo}#{gitcode_pr} "
                    f"parent={parent.gitcode_comment_id}: {exc}",
                )
                used_reply_fallback = True
        elif wants_reply:
            used_reply_fallback = True

        include_reply_meta = used_reply_fallback
        body = self._build_body(
            comment,
            parent=parent,
            include_reply_meta=include_reply_meta,
            include_location=False,
        )

        # Replies must not open a brand-new DiffNote thread when thread attach failed.
        if (
            not used_reply_fallback
            and comment.is_review
            and comment.path
            and comment.commit_id
        ):
            # Diff post already anchors path/line — omit Location noise from body.
            review_body = self._build_body(
                comment,
                parent=parent,
                include_reply_meta=include_reply_meta,
                include_location=False,
            )
            try:
                gitcode_id = self._post_pull_comment(
                    gitcode_owner=gitcode_owner,
                    gitcode_repo=gitcode_repo,
                    gitcode_pr=gitcode_pr,
                    body=review_body,
                    commit_id=comment.commit_id,
                    path=comment.path,
                    position=comment.line if comment.line > 0 else None,
                )
                return ReverseWritebackResult(
                    github_comment_id=comment.comment_id,
                    gitcode_comment_id=gitcode_id,
                    comment_kind="review",
                    used_reply_fallback=used_reply_fallback,
                )
            except Exception as exc:
                log(
                    "bot2",
                    f"gitcode review comment failed {gitcode_owner}/{gitcode_repo}#"
                    f"{gitcode_pr} path={comment.path}:{comment.line}: {exc}; "
                    f"falling back to PR conversation comment",
                )
                # Conversation fallback needs the Location hint.
                body = self._build_body(
                    comment,
                    parent=parent,
                    include_reply_meta=include_reply_meta,
                    include_location=True,
                )
        if used_reply_fallback and comment.is_review:
            # Keep location hint in conversation fallback for review replies.
            body = self._build_body(
                comment,
                parent=parent,
                include_reply_meta=True,
                include_location=True,
            )

        gitcode_id = self._post_pull_comment(
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
            gitcode_pr=gitcode_pr,
            body=body,
        )
        return ReverseWritebackResult(
            github_comment_id=comment.comment_id,
            gitcode_comment_id=gitcode_id,
            comment_kind="issue",
            used_reply_fallback=used_reply_fallback,
        )
