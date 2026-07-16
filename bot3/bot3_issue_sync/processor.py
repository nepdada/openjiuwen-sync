"""Idempotent GitCode issue-to-GitHub issue synchronization."""

from __future__ import annotations

from typing import Any

import httpx

from shared.logging.console import log

from .config import Bot3Config
from .events import (
    IssueClosed,
    IssueCommentCreated,
    IssueCommentUpdated,
    IssueEvent,
    IssueOpened,
    IssueReopened,
    IssueUpdated,
)
from shared.gitcode_comments.rules import denylist_block_reason

from .field_sync import github_issue_fields
from .filters import is_github_pull_request_issue
from .metadata import (
    format_github_comment_body,
    format_github_issue_body,
    parse_comment_meta,
    parse_issue_meta,
)
from .mirror import resolve_github_repo
from .state import CommentMapping, IssueMapping, StateStore


def find_github_issue_by_meta(
    client: Any,
    github_repo: str,
    gitcode_repo: str,
    issue_number: int,
    issue_url: str,
) -> int | None:
    """Find a mirrored issue by its hidden metadata or source URL."""
    github_issue_number, _ = _find_github_issue_match(
        client, github_repo, gitcode_repo, issue_number, issue_url
    )
    return github_issue_number


def _find_github_issue_match(
    client: Any,
    github_repo: str,
    gitcode_repo: str,
    issue_number: int,
    issue_url: str,
) -> tuple[int | None, bool]:
    """Return a unique recovery match and whether multiple matches were found."""
    matches: set[int] = set()
    for candidate in client.list_issues(
        github_repo, state="all", per_page=100, max_pages=5
    ):
        if is_github_pull_request_issue(candidate):
            continue
        number = candidate.get("number")
        if not isinstance(number, int) or number <= 0:
            continue
        body = candidate.get("body")
        body = body if isinstance(body, str) else ""
        try:
            metadata = parse_issue_meta(body)
        except (TypeError, ValueError):
            metadata = None
        if metadata and (
            metadata.get("gitcode_repo") == gitcode_repo
            and metadata.get("gitcode_issue_number") == str(issue_number)
            and metadata.get("gitcode_issue_url") == issue_url
        ):
            matches.add(number)
        elif _body_contains_source_url(body, issue_url):
            matches.add(number)
    if len(matches) == 1:
        return matches.pop(), False
    return None, len(matches) > 1


def _find_github_comment_match(
    client: Any,
    github_repo: str,
    github_issue_number: int,
    gitcode_repo: str,
    gitcode_issue_number: int,
    gitcode_comment_id: str,
    comment_url: str,
) -> tuple[int | None, bool]:
    """Return a unique mirrored comment match below one GitHub issue."""
    matches: set[int] = set()
    for candidate in client.list_issue_comments(
        github_repo, github_issue_number, per_page=100, max_pages=10
    ):
        comment_id = candidate.get("id")
        if isinstance(comment_id, bool):
            continue
        try:
            comment_id = int(comment_id)
        except (TypeError, ValueError):
            continue
        if comment_id <= 0:
            continue
        body = candidate.get("body")
        body = body if isinstance(body, str) else ""
        try:
            metadata = parse_comment_meta(body)
        except (TypeError, ValueError):
            metadata = None
        if metadata and (
            metadata.get("gitcode_repo") == gitcode_repo
            and metadata.get("gitcode_issue_number") == str(gitcode_issue_number)
            and metadata.get("gitcode_comment_id") == gitcode_comment_id
            and metadata.get("gitcode_comment_url") == comment_url
        ):
            matches.add(comment_id)
        elif _body_contains_source_url(body, comment_url):
            matches.add(comment_id)
    if len(matches) == 1:
        return matches.pop(), False
    return None, len(matches) > 1


def _body_contains_source_url(body: str, source_url: str) -> bool:
    """Match a source URL without treating an issue-number prefix as a match."""
    if not source_url:
        return False
    start = 0
    while True:
        index = body.find(source_url, start)
        if index < 0:
            return False
        end = index + len(source_url)
        if end == len(body) or not body[end].isdigit():
            return True
        start = end


class IssueSyncProcessor:
    """Process normalized GitCode issue events using local state and recovery."""

    def __init__(self, config: Bot3Config, state: StateStore, client: Any) -> None:
        self._config = config
        self._state = state
        self._client = client

    def process(self, event: IssueEvent) -> str:
        if event.delivery_id and self._state.seen_delivery(event.delivery_id):
            return self._finish(event, "skipped", "duplicate delivery")

        resolution = resolve_github_repo(self._config.mirror_map, event.gitcode_repo)
        if resolution.status != "ok":
            return self._finish(
                event,
                resolution.status,
                f"{resolution.status} GitCode repository mapping",
            )
        github_repo = resolution.github_repo

        if isinstance(event, (IssueCommentCreated, IssueCommentUpdated)):
            return self._process_comment(event, github_repo)

        if isinstance(event, IssueOpened):
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if not self._has_title(event):
                return self._finish(event, "skipped", "partial issue content")
            if mapping:
                self._update_issue(event, mapping)
                return self._finish(event, "updated", "updated existing issue")
            mapping = self._create_issue(event, github_repo)
            return self._finish(event, "created", "created issue")

        if isinstance(event, IssueUpdated):
            if not self._has_complete_content(event):
                return self._finish(event, "skipped", "partial issue update")
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if mapping is None:
                self._create_issue(event, github_repo)
                return self._finish(event, "created", "created issue from update")
            self._update_issue(event, mapping)
            return self._finish(event, "updated", "updated issue")

        if isinstance(event, IssueClosed):
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if mapping is None:
                return self._finish(event, "skipped", "missing issue mapping")
            self._client.close_issue(mapping.github_repo, mapping.github_issue_number)
            return self._finish(event, "closed", "closed issue")

        if isinstance(event, IssueReopened):
            if not self._config.enable_reopen_sync:
                return self._finish(event, "skipped", "reopen synchronization disabled")
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if mapping is None:
                return self._finish(event, "skipped", "missing issue mapping")
            self._client.reopen_issue(mapping.github_repo, mapping.github_issue_number)
            return self._finish(event, "reopened", "reopened issue")

        return self._finish(event, "skipped", "unsupported event")

    def ensure_parent_issue(self, event: IssueCommentCreated | IssueCommentUpdated) -> IssueMapping | None:
        """Find, recover, or create the GitHub parent issue for a comment event."""
        resolution = resolve_github_repo(self._config.mirror_map, event.gitcode_repo)
        if resolution.status != "ok":
            return None
        return self._ensure_parent_issue(event, resolution.github_repo)

    def _process_comment(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        github_repo: str,
    ) -> str:
        if not event.comment_body.strip():
            return self._finish(event, "skipped", "blank comment body")

        deny_reason = denylist_block_reason(event.comment_body)
        if deny_reason:
            return self._finish(event, "skipped", deny_reason)

        parent = self._ensure_parent_issue(event, github_repo)
        if parent is None:
            return self._finish(event, "skipped", "missing parent issue mapping")

        mapping = self._state.get_comment(
            event.gitcode_repo, event.gitcode_issue_number, event.gitcode_comment_id
        )
        if mapping is not None:
            if isinstance(event, IssueCommentUpdated):
                self._update_comment(event, mapping)
                return self._finish(event, "updated", "updated existing comment")
            return self._finish(event, "commented", "comment already mapped")

        mapping, ambiguous_recovery = self._recover_comment(event, parent)
        if ambiguous_recovery:
            return self._finish(event, "skipped", "ambiguous comment recovery match")
        if mapping is not None:
            if isinstance(event, IssueCommentUpdated):
                self._update_comment(event, mapping)
                return self._finish(event, "updated", "updated recovered comment")
            return self._finish(event, "commented", "recovered existing comment")

        mapping = self._create_comment(event, parent)
        return self._finish(event, "created", "created comment")

    def _ensure_parent_issue(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        github_repo: str,
    ) -> IssueMapping | None:
        mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
        if mapping is not None:
            return mapping
        if ambiguous_recovery:
            log(
                "bot3",
                f"action=skipped event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} ambiguous parent recovery match",
            )
            return None
        if not self._has_title(event):
            log(
                "bot3",
                f"action=skipped event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} incomplete embedded parent issue",
            )
            return None
        return self._create_issue(event, github_repo)

    def _recover_comment(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        parent: IssueMapping,
    ) -> tuple[CommentMapping | None, bool]:
        github_comment_id, ambiguous_recovery = _find_github_comment_match(
            self._client,
            parent.github_repo,
            parent.github_issue_number,
            event.gitcode_repo,
            event.gitcode_issue_number,
            event.gitcode_comment_id,
            event.comment_html_url,
        )
        if github_comment_id is None:
            return None, ambiguous_recovery
        mapping = CommentMapping(
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_comment_id=event.gitcode_comment_id,
            github_repo=parent.github_repo,
            github_issue_number=parent.github_issue_number,
            github_comment_id=github_comment_id,
        )
        self._persist_comment_mapping(mapping)
        return mapping, False

    def _create_comment(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        parent: IssueMapping,
    ) -> CommentMapping:
        created = self._client.create_comment(
            parent.github_repo,
            parent.github_issue_number,
            self._render_comment_body(event),
        )
        mapping = CommentMapping(
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_comment_id=event.gitcode_comment_id,
            github_repo=parent.github_repo,
            github_issue_number=parent.github_issue_number,
            github_comment_id=int(created["id"]),
        )
        self._persist_comment_mapping(mapping)
        return mapping

    def _update_comment(
        self, event: IssueCommentCreated | IssueCommentUpdated, mapping: CommentMapping
    ) -> None:
        self._client.update_comment(
            mapping.github_repo,
            mapping.github_comment_id,
            self._render_comment_body(event),
        )

    @staticmethod
    def _render_comment_body(
        event: IssueCommentCreated | IssueCommentUpdated,
    ) -> str:
        return format_github_comment_body(
            body=event.comment_body,
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_comment_id=event.gitcode_comment_id,
            gitcode_comment_url=event.comment_html_url,
            gitcode_author=event.gitcode_author,
        )

    @staticmethod
    def _has_complete_content(event: IssueEvent) -> bool:
        return bool(event.title.strip() and event.body.strip())

    @staticmethod
    def _has_title(event: IssueEvent) -> bool:
        return bool(event.title.strip())

    def _get_or_recover(
        self, event: IssueEvent, github_repo: str
    ) -> tuple[IssueMapping | None, bool, bool]:
        mapping = self._state.get_issue(event.gitcode_repo, event.gitcode_issue_number)
        if mapping is None and event.gitcode_issue_id:
            mapping = self._state.get_issue_by_id(
                event.gitcode_repo, event.gitcode_issue_id
            )
        if mapping is not None:
            return mapping, False, False

        issue_number, ambiguous_recovery = _find_github_issue_match(
            self._client,
            github_repo,
            event.gitcode_repo,
            event.gitcode_issue_number,
            event.html_url,
        )
        if issue_number is None:
            return None, False, ambiguous_recovery
        mapping = IssueMapping(
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_issue_id=event.gitcode_issue_id,
            github_repo=github_repo,
            github_issue_number=issue_number,
        )
        self._persist_mapping(mapping)
        return mapping, True, False

    def _create_issue(self, event: IssueEvent, github_repo: str) -> IssueMapping:
        initial_body = self._render_body(event, github_repo, github_issue_number=0)
        created = self._client.create_issue(github_repo, event.title, initial_body)
        number = int(created["number"])
        mapping = IssueMapping(
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_issue_id=event.gitcode_issue_id,
            github_repo=github_repo,
            github_issue_number=number,
            github_issue_node_id=str(created.get("node_id") or created.get("id") or ""),
        )
        self._persist_mapping(mapping)
        self._update_issue_resilient(
            github_repo,
            number,
            body=self._render_body(event, github_repo, github_issue_number=number),
            **self._field_kwargs(event),
        )
        return mapping

    def _update_issue(self, event: IssueEvent, mapping: IssueMapping) -> None:
        self._update_issue_resilient(
            mapping.github_repo,
            mapping.github_issue_number,
            title=event.title,
            body=self._render_body(
                event,
                mapping.github_repo,
                github_issue_number=mapping.github_issue_number,
            ),
            **self._field_kwargs(event),
        )
        if event.gitcode_issue_id and not mapping.gitcode_issue_id:
            mapping.gitcode_issue_id = event.gitcode_issue_id
            self._persist_mapping(mapping)

    def _update_issue_resilient(
        self, repo: str, number: int, **kwargs: Any
    ) -> None:
        """Update the issue; if the org rejects the native type, retry without it."""
        try:
            result = self._client.update_issue(repo, number, **kwargs)
        except httpx.HTTPStatusError as exc:
            if "type" not in kwargs or exc.response.status_code != 422:
                raise
            log(
                "bot3",
                f"github rejected issue type {kwargs['type']!r} on {repo}#{number}; "
                "retrying without native type",
            )
            kwargs.pop("type")
            result = self._client.update_issue(repo, number, **kwargs)
        if "type" in kwargs:
            applied = result.get("type") if isinstance(result, dict) else None
            log(
                "bot3",
                f"github issue type applied={applied!r} requested={kwargs['type']!r} "
                f"on {repo}#{number}",
            )

    @staticmethod
    def _field_kwargs(event: IssueEvent) -> dict[str, Any]:
        """Labels/type kwargs for update_issue; empty when webhook had no field data."""
        labels, native_type = github_issue_fields(
            labels=event.labels,
            priority=event.priority,
            issue_type=event.issue_type,
        )
        kwargs: dict[str, Any] = {}
        if labels is not None:
            kwargs["labels"] = labels
        if native_type is not None:
            kwargs["type"] = native_type
        # Always log so missing issue_type is visible in ops.
        log(
            "bot3",
            "fields "
            f"raw_labels={event.labels!r} raw_priority={event.priority!r} "
            f"raw_issue_type={event.issue_type!r} "
            f"github_labels={kwargs.get('labels')!r} "
            f"github_type={kwargs.get('type')!r}",
        )
        return kwargs

    @staticmethod
    def _render_body(
        event: IssueEvent, github_repo: str, *, github_issue_number: int
    ) -> str:
        return format_github_issue_body(
            body=event.body,
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_id=event.gitcode_issue_id,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_issue_url=event.html_url,
            github_repo=github_repo,
            github_issue_number=github_issue_number,
            gitcode_author=event.gitcode_author,
        )

    def _persist_mapping(self, mapping: IssueMapping) -> None:
        self._state.put_issue(mapping)
        self._state.save()

    def _persist_comment_mapping(self, mapping: CommentMapping) -> None:
        self._state.put_comment(mapping)
        self._state.save()

    def _finish(self, event: IssueEvent, action: str, message: str) -> str:
        if event.delivery_id:
            self._state.mark_delivery(event.delivery_id)
            self._state.save()
        log(
            "bot3",
            (
                f"action={action} event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} "
                f"gitcode_issue={event.gitcode_issue_number} {message}"
            ),
        )
        return action
