"""Idempotent GitCode issue-to-GitHub issue synchronization."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

import httpx

from .logutil import log

from shared.config.mirror_map import MirrorMap

from .body_rewrite import BodyRewriter
from .config import Bot3Config
from .echo import (
    hash_title,
    hash_user_body,
    is_create_echo,
    is_edit_echo,
    is_side_body_known,
    normalize_user_body,
)

from .events import (
    IssueClosed,
    IssueCommentCreated,
    IssueCommentDeleted,
    IssueCommentUpdated,
    IssueEvent,
    IssueOpened,
    IssueReopened,
    IssueUpdated,
)
from shared.gitcode_comments.rules import denylist_block_reason

from .field_sync import (
    PRIORITY_LABEL_PREFIX,
    github_issue_fields,
    issue_field_fingerprint,
)
from .filters import is_github_pull_request_issue, is_security_issue
from .gitcode_client import is_gitcode_rate_limited
from .metadata import (
    format_github_comment_body,
    format_github_issue_body,
    parse_comment_meta,
    parse_issue_meta,
)
from .mirror import resolve_github_repo
from .state import CommentMapping, IssueMapping, StateStore, issue_key

_issue_create_locks: dict[str, threading.Lock] = {}
_issue_create_locks_guard = threading.Lock()


def _issue_create_lock(
    gitcode_repo: str,
    gitcode_issue_number: int,
    mirror_map: MirrorMap | None = None,
) -> threading.Lock:
    if mirror_map is not None:
        gitcode_repo = mirror_map.canonicalize_gitcode(gitcode_repo)
    key = issue_key(gitcode_repo, gitcode_issue_number)
    with _issue_create_locks_guard:
        lock = _issue_create_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _issue_create_locks[key] = lock
        return lock


def find_github_issue_by_meta(
    client: Any,
    github_repo: str,
    gitcode_repo: str,
    issue_number: int,
    issue_url: str,
    mirror_map: MirrorMap | None = None,
) -> int | None:
    """Find a mirrored issue by its hidden metadata or source URL."""
    github_issue_number, _ = _find_github_issue_match(
        client, github_repo, gitcode_repo, issue_number, issue_url, mirror_map
    )
    return github_issue_number


def _same_gitcode(
    mirror_map: MirrorMap | None, left: str, right: str
) -> bool:
    if mirror_map is None:
        return left == right
    return mirror_map.same_gitcode(left, right)


def _find_github_issue_match(
    client: Any,
    github_repo: str,
    gitcode_repo: str,
    issue_number: int,
    issue_url: str,
    mirror_map: MirrorMap | None = None,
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
            _same_gitcode(mirror_map, metadata.get("gitcode_repo") or "", gitcode_repo)
            and metadata.get("gitcode_issue_number") == str(issue_number)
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
    mirror_map: MirrorMap | None = None,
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
            _same_gitcode(mirror_map, metadata.get("gitcode_repo") or "", gitcode_repo)
            and metadata.get("gitcode_issue_number") == str(gitcode_issue_number)
            and metadata.get("gitcode_comment_id") == gitcode_comment_id
        ):
            matches.add(comment_id)
        elif _body_contains_source_url(body, comment_url):
            matches.add(comment_id)
    if len(matches) == 1:
        return matches.pop(), False
    return None, len(matches) > 1


def _string(value: Any) -> str:
    return "" if value is None else str(value)


def _labels_from_detail(detail: dict[str, Any]) -> tuple[str, ...] | None:
    """Label names from a GitCode issue detail, or None when field is absent."""
    raw = detail.get("labels")
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        return None
    names: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = _string(item.get("name") or item.get("title")).strip()
        else:
            continue
        if name:
            names.append(name)
    return tuple(names)


def _reports_label_change(event: IssueEvent) -> bool:
    """Whether this webhook's ``changes`` says the label set moved."""
    return any("label" in key for key in event.changed_fields)


def _ordinary_github_labels(labels: list[str] | None) -> list[str]:
    """GitHub labels with ``priority/*`` stripped (those ride on severity)."""
    return [
        name
        for name in (labels or [])
        if not name.startswith(PRIORITY_LABEL_PREFIX)
    ]


def _restrict_to_changed_fields(
    kwargs: dict[str, Any], event: IssueEvent
) -> dict[str, Any]:
    """Drop fields this webhook does not report as changed.

    GitCode sends a full field snapshot on every update, but the snapshot is
    taken when the edit is queued and can predate a concurrent change. Applying
    it blindly reverts that change: on GitCode #1649 an ``add assign`` webhook
    still carried ``labels: []`` from before the repo bot labelled the issue,
    and unlabelled sig/sig-agent-core on GH #849. Only ``changes`` says what
    actually moved (``enterprise_labels`` / ``custom_issue_severity`` /
    ``category`` on openJiuwen). Keys are matched loosely so GitCode naming
    variants still register — a stray match only restores the old snapshot
    behaviour, while a miss would silently stop syncing that field.

    Webhooks without ``changes`` keep the snapshot behaviour; nothing better to
    go on.
    """
    if not event.changed_fields:
        return kwargs
    changed = event.changed_fields
    labels_changed = _reports_label_change(event)
    priority_changed = any(
        "severity" in key or "priority" in key for key in changed
    )
    type_changed = any(
        "type" in key or "categor" in key or "tracker" in key for key in changed
    )
    restricted = dict(kwargs)
    if not type_changed:
        restricted.pop("type", None)
    if labels_changed:
        return restricted
    labels = restricted.pop("labels", None)
    if priority_changed:
        # Severity is rendered as a ``priority/*`` label, but GitHub's label set
        # is a full replace: sending this snapshot would drop labels GitCode
        # cannot see (Prow's ``lgtm``) and, when the snapshot is stale, labels it
        # simply had not observed yet. Swap only the priority label.
        priority_label = next(
            (
                name
                for name in (labels or [])
                if name.startswith(PRIORITY_LABEL_PREFIX)
            ),
            None,
        )
        if priority_label is not None:
            restricted["priority_label"] = priority_label
    return restricted


def _field_text_from_detail(detail: dict[str, Any], *keys: str) -> str | None:
    """First non-empty display string among ``keys`` (handles nested detail)."""
    for key in keys:
        value = detail.get(key)
        if isinstance(value, dict):
            text = _string(value.get("title") or value.get("name")).strip()
        else:
            text = _string(value).strip()
        if text and text.lower() not in {"none", "null"}:
            return text
    return None


def _detail_is_closed(detail: dict[str, Any]) -> bool:
    state = _string(detail.get("state")).strip().lower()
    if state in {"closed", "rejected"}:
        return True
    issue_state = _string(detail.get("issue_state")).strip().lower()
    return issue_state in {"closed", "rejected"}


def _comment_sort_key(raw: dict[str, Any]) -> tuple[str, int]:
    created = _string(raw.get("created_at"))
    try:
        cid = int(raw.get("id"))
    except (TypeError, ValueError):
        cid = 0
    return (created, cid)


def _comment_author(raw: dict[str, Any]) -> str | None:
    for key in ("user", "author"):
        value = raw.get(key)
        if isinstance(value, dict):
            login = _string(
                value.get("login") or value.get("username") or value.get("name")
            ).strip()
            if login and not login.isdigit():
                return login if login.startswith("@") else f"@{login}"
    return None


def _comment_html_url(
    raw: dict[str, Any], event: IssueEvent, comment_id: str
) -> str:
    for key in ("html_url", "url"):
        url = _string(raw.get(key)).strip()
        if url:
            return url
    return f"{event.html_url}#note_{comment_id}"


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

    def __init__(
        self,
        config: Bot3Config,
        state: StateStore,
        client: Any,
        gitcode_client: Any | None = None,
    ) -> None:
        self._config = config
        self._state = state
        self._client = client
        self._gitcode_client = gitcode_client
        self._rewriter = BodyRewriter(
            state,
            bot1_state_file=config.bot1_state_file,
            bot4_state_file=config.bot4_state_file,
            bot0_state_file=config.bot0_state_file,
        )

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

        if isinstance(event, (IssueCommentCreated, IssueCommentUpdated, IssueCommentDeleted)):
            return self._process_comment(event, github_repo)

        if isinstance(event, IssueOpened):
            echo = self._handle_gitcode_create_echo(event, github_repo)
            if echo is not None:
                return echo
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if not self._has_title(event):
                return self._finish(event, "skipped", "partial issue content")
            if mapping:
                if self._should_halt_existing_sync(event):
                    self._sync_security_issue_type(event, mapping)
                    return self._finish(
                        event, "updated", "security issue type synced; content halted"
                    )
                if self._update_issue(event, mapping) == "skipped":
                    return self._finish(event, "skipped", "edit echo")
                return self._finish(event, "updated", "updated existing issue")
            skip, detail, detail_loaded = self._prepare_issue_create(event)
            if skip == "skip":
                return self._finish(event, "skipped", "skipped issue type")
            if skip == "defer":
                return self._finish(event, "deferred", "issue type lookup failed")
            echo = self._handle_gitcode_create_echo(
                event, github_repo, detail=detail
            )
            if echo is not None:
                return echo
            mapping = self._create_issue(
                event,
                github_repo,
                gitcode_detail=detail,
                gitcode_detail_loaded=detail_loaded,
            )
            return self._finish(event, "created", "created issue")

        if isinstance(event, IssueUpdated):
            if not self._has_complete_content(event):
                return self._finish(event, "skipped", "partial issue update")
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if mapping is None:
                skip, detail, detail_loaded = self._prepare_issue_create(event)
                if skip == "skip":
                    return self._finish(event, "skipped", "skipped issue type")
                if skip == "defer":
                    return self._finish(event, "deferred", "issue type lookup failed")
                echo = self._handle_gitcode_create_echo(
                    event, github_repo, detail=detail
                )
                if echo is not None:
                    return echo
                self._create_issue(
                    event,
                    github_repo,
                    gitcode_detail=detail,
                    gitcode_detail_loaded=detail_loaded,
                )
                return self._finish(event, "created", "created issue from update")
            if self._should_halt_existing_sync(event):
                self._sync_security_issue_type(event, mapping)
                return self._finish(
                    event, "updated", "security issue type synced; content halted"
                )
            if self._update_issue(event, mapping) == "skipped":
                return self._finish(event, "skipped", "edit echo")
            return self._finish(event, "updated", "updated issue")

        if isinstance(event, IssueClosed):
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                return self._finish(event, "skipped", "ambiguous recovery match")
            if mapping is None:
                return self._finish(event, "skipped", "missing issue mapping")
            # Close/reopen still sync for security issues; only content/comments halt.
            self._client.close_issue(mapping.github_repo, mapping.github_issue_number)
            self._state.set_issue_closed(
                mapping.gitcode_repo, mapping.gitcode_issue_number, closed=True
            )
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
            self._state.set_issue_closed(
                mapping.gitcode_repo, mapping.gitcode_issue_number, closed=False
            )
            return self._finish(event, "reopened", "reopened issue")

        return self._finish(event, "skipped", "unsupported event")

    def ensure_parent_issue(self, event: IssueCommentCreated | IssueCommentUpdated) -> IssueMapping | None:
        """Find, recover, or create the GitHub parent issue for a comment event."""
        resolution = resolve_github_repo(self._config.mirror_map, event.gitcode_repo)
        if resolution.status != "ok":
            return None
        mapping, _outcome = self._ensure_parent_issue(event, resolution.github_repo)
        return mapping

    def _process_comment(
        self,
        event: IssueCommentCreated | IssueCommentUpdated | IssueCommentDeleted,
        github_repo: str,
    ) -> str:
        if isinstance(event, IssueCommentDeleted):
            if self._should_halt_existing_sync(event):
                return self._finish(event, "skipped", "security issue content sync halted")
            return self._delete_comment(event)

        if isinstance(event, IssueCommentCreated):
            meta = self._parse_comment_meta(event.comment_body)
            if is_create_echo(
                meta_source=(meta or {}).get("source"), inbound_side="gitcode"
            ):
                if self._recover_comment_create_echo(event, github_repo, meta):
                    return self._finish(
                        event, "recovered", "recovered comment create-echo mappings"
                    )
                return self._finish(event, "skipped", "invalid comment create-echo metadata")
        if not event.comment_body.strip():
            return self._finish(event, "skipped", "blank comment body")

        deny_reason = denylist_block_reason(event.comment_body)
        if deny_reason:
            return self._finish(event, "skipped", deny_reason)

        parent, parent_outcome = self._ensure_parent_issue(event, github_repo)
        if parent is None:
            if parent_outcome == "deferred":
                return self._finish(event, "deferred", "issue type lookup failed")
            return self._finish(event, "skipped", "missing parent issue mapping")
        if self._should_halt_existing_sync(event):
            return self._finish(event, "skipped", "security issue content sync halted")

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

    def _delete_comment(self, event: IssueCommentDeleted) -> str:
        mapping = self._state.get_comment(
            event.gitcode_repo, event.gitcode_issue_number, event.gitcode_comment_id
        )
        if mapping is None:
            return self._finish(event, "skipped", "missing comment mapping")
        self._client.delete_comment(mapping.github_repo, mapping.github_comment_id)
        self._state.delete_comment(
            event.gitcode_repo, event.gitcode_issue_number, event.gitcode_comment_id
        )
        return self._finish(event, "deleted", "deleted GitHub comment")

    def _ensure_parent_issue(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        github_repo: str,
    ) -> tuple[IssueMapping | None, str]:
        """Return ``(mapping, outcome)`` with outcome ok|deferred|skipped."""
        mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
        if mapping is not None:
            return mapping, "ok"
        if ambiguous_recovery:
            log(
                "bot3",
                f"action=skipped event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} ambiguous parent recovery match",
                verbose=True,
            )
            return None, "skipped"
        if not self._has_title(event):
            log(
                "bot3",
                f"action=skipped event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} incomplete embedded parent issue",
                verbose=True,
            )
            return None, "skipped"
        skip, detail, detail_loaded = self._prepare_issue_create(event)
        if skip == "skip":
            log(
                "bot3",
                f"action=skipped event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} skipped issue type",
                verbose=True,
            )
            return None, "skipped"
        if skip == "defer":
            log(
                "bot3",
                f"action=deferred event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} gitcode_issue="
                f"{event.gitcode_issue_number} issue type lookup failed",
            )
            return None, "deferred"
        return (
            self._create_issue(
                event,
                github_repo,
                gitcode_detail=detail,
                gitcode_detail_loaded=detail_loaded,
            ),
            "ok",
        )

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
            self._config.mirror_map,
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
            self._render_comment_body(event, parent.github_repo),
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
        self._set_comment_sync_meta(event, github_repo=parent.github_repo)
        return mapping

    def _update_comment(
        self, event: IssueCommentCreated | IssueCommentUpdated, mapping: CommentMapping
    ) -> None:
        rewritten = self._github_user_body(event.comment_body, mapping.github_repo)
        inbound_hash = hash_user_body(event.comment_body)
        if is_side_body_known(
            inbound_hash=inbound_hash,
            side_body_hash=mapping.gitcode_body_hash or None,
        ) or is_edit_echo(
            inbound_hash=inbound_hash,
            stored_hash=mapping.body_hash or None,
            last_write_source=mapping.last_write_source or None,
            inbound_side="gitcode",
            side_body_hash=mapping.gitcode_body_hash or None,
        ):
            return
        body = self._render_comment_body(event, mapping.github_repo, user_body=rewritten)
        try:
            self._client.update_comment(
                mapping.github_repo,
                mapping.github_comment_id,
                body,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            # GitHub comment was deleted (or never existed); recreate and remap.
            created = self._client.create_comment(
                mapping.github_repo,
                mapping.github_issue_number,
                body,
            )
            mapping.github_comment_id = int(created["id"])
            self._persist_comment_mapping(mapping)
            log(
                "bot3",
                f"recreated GitHub comment after 404 "
                f"{mapping.github_repo}#{mapping.github_issue_number} "
                f"gitcode_comment={event.gitcode_comment_id} "
                f"github_comment={mapping.github_comment_id}",
            )
        self._set_comment_sync_meta(
            event, github_repo=mapping.github_repo, user_body=rewritten
        )

    def _render_comment_body(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        github_repo: str,
        *,
        user_body: str | None = None,
    ) -> str:
        body = (
            user_body
            if user_body is not None
            else self._github_user_body(event.comment_body, github_repo)
        )
        return format_github_comment_body(
            body=body,
            gitcode_repo=event.gitcode_repo,
            gitcode_issue_number=event.gitcode_issue_number,
            gitcode_comment_id=event.gitcode_comment_id,
            gitcode_comment_url=event.comment_html_url,
            gitcode_author=event.gitcode_comment_author,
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
            self._config.mirror_map,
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

    def _try_fetch_gitcode_issue(
        self, event: IssueEvent, *, reraise_rate_limit: bool = False
    ) -> dict[str, Any] | None:
        """Best-effort GitCode issue detail; ``None`` on failure (caller may retry).

        Security type lookup before create must not swallow GitCode quota errors:
        those need the durable pending to wait out the hour window. Enrich after
        a GitHub issue already exists stays best-effort (``reraise_rate_limit``
        defaults to False).
        """
        if self._gitcode_client is None:
            return None
        try:
            detail = self._gitcode_client.get_issue(
                event.gitcode_repo, event.gitcode_issue_number
            )
        except Exception as exc:  # noqa: BLE001 - best-effort pre-create lookup
            if reraise_rate_limit and is_gitcode_rate_limited(exc):
                raise
            log(
                "bot3",
                f"gitcode issue detail fetch failed "
                f"{event.gitcode_repo}#{event.gitcode_issue_number}: {exc}",
            )
            return None
        return detail if isinstance(detail, dict) else None

    def _should_halt_existing_sync(self, event: IssueEvent) -> bool:
        """Halt content/comment sync using a sticky flag driven by webhooks.

        When the webhook clearly shows a security type / security_hole /
        confidential signal, set ``mapping.security_sync_halted`` and persist.
        When it clearly shows a non-security type or explicit non-hole, clear
        the flag. Ambiguous webhooks (no type/hole) keep the previous flag —
        no GitCode ``get_issue`` on the hot path.
        """
        mapping = self._state.get_issue(
            event.gitcode_repo, event.gitcode_issue_number
        )
        if mapping is None and event.gitcode_issue_id:
            mapping = self._state.get_issue_by_id(
                event.gitcode_repo, event.gitcode_issue_id
            )
        if mapping is None:
            return False

        decision = self._webhook_security_decision(event)
        if decision is True:
            if not mapping.security_sync_halted:
                mapping.security_sync_halted = True
                self._persist_mapping(mapping)
                log(
                    "bot3",
                    "security sync halt ON "
                    f"issue_type={event.issue_type!r} "
                    f"security_hole={event.security_hole!r} "
                    f"{event.gitcode_repo}#{event.gitcode_issue_number}",
                )
            return True
        if decision is False:
            if mapping.security_sync_halted:
                mapping.security_sync_halted = False
                self._persist_mapping(mapping)
                log(
                    "bot3",
                    "security sync halt OFF "
                    f"issue_type={event.issue_type!r} "
                    f"security_hole={event.security_hole!r} "
                    f"{event.gitcode_repo}#{event.gitcode_issue_number}",
                )
            return False
        return mapping.security_sync_halted

    def _webhook_security_decision(self, event: IssueEvent) -> bool | None:
        """Return True/False when webhook is conclusive; None if ambiguous."""
        if is_security_issue(
            issue_type=event.issue_type,
            skip_types=self._config.skip_issue_types,
            security_hole=event.security_hole,
        ):
            return True
        if event.security_hole is False:
            return False
        webhook_type = (event.issue_type or "").strip()
        if webhook_type and not is_security_issue(
            issue_type=webhook_type,
            skip_types=self._config.skip_issue_types,
        ):
            # Explicit non-security type → resume (until a later security signal).
            return False
        return None

    def _sync_security_issue_type(
        self,
        event: IssueEvent,
        mapping: IssueMapping,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Push native issue type only so GitHub admins can see Security-Bug etc.

        Uses webhook/type from ``detail`` when provided. Does not fetch GitCode
        on the sticky-halt hot path (avoids an API call on every ambiguous update).
        """
        issue_type = (event.issue_type or "").strip() or None
        if not issue_type and isinstance(detail, dict):
            issue_type = _field_text_from_detail(
                detail, "issue_type_detail", "issue_type"
            )
        if not issue_type:
            return
        _, native_type = github_issue_fields(
            labels=None, priority=None, issue_type=issue_type
        )
        if native_type is None:
            return
        try:
            self._update_issue_resilient(
                mapping.github_repo,
                mapping.github_issue_number,
                type=native_type,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort type-only sync
            log(
                "bot3",
                "security issue type sync failed "
                f"{mapping.github_repo}#{mapping.github_issue_number} "
                f"type={native_type!r}: {exc}",
            )

    def _prepare_issue_create(
        self, event: IssueEvent
    ) -> tuple[str, dict[str, Any] | None, bool]:
        """Decide create/skip/defer + prefetch detail for enrich.

        Returns ``(outcome, detail, detail_loaded)`` where outcome is:
        - ``"ok"``: safe to create (reuse ``detail`` in enrich when loaded)
        - ``"skip"``: security issue (type / security_hole / confidential) —
          do not create
        - ``"defer"``: security filter is on, webhook has no type/hole signal,
          and GitCode lookup failed — do not create (fail closed). A later
          update event can retry once the API is healthy.

        When ``detail_loaded`` is True, enrich must not call ``get_issue``
        again. Fetch failures leave ``detail_loaded`` False so enrich can
        retry on the ``"ok"`` path (webhook already carried a non-skip type).
        """
        if is_security_issue(
            issue_type=event.issue_type,
            skip_types=self._config.skip_issue_types,
            security_hole=event.security_hole,
        ):
            log(
                "bot3",
                "skipping GitHub create for security issue "
                f"issue_type={event.issue_type!r} "
                f"security_hole={event.security_hole!r} "
                f"{event.gitcode_repo}#{event.gitcode_issue_number}",
            )
            return "skip", None, False

        webhook_type = (event.issue_type or "").strip()
        webhook_hole_known = event.security_hole is not None
        must_lookup = (
            not webhook_type
            and not webhook_hole_known
            and bool(self._config.skip_issue_types)
        )
        detail: dict[str, Any] | None = None
        detail_loaded = False
        if self._gitcode_client is not None:
            detail = self._try_fetch_gitcode_issue(
                event, reraise_rate_limit=must_lookup
            )
            if detail is not None:
                detail_loaded = True
                api_type = _field_text_from_detail(
                    detail, "issue_type_detail", "issue_type"
                )
                if is_security_issue(
                    issue_type=webhook_type or api_type,
                    skip_types=self._config.skip_issue_types,
                    security_hole=(
                        True
                        if event.security_hole is True
                        else detail.get("security_hole")
                    ),
                    visibility_reason=detail.get("visibility_reason")
                    or detail.get("visibility"),
                ):
                    log(
                        "bot3",
                        "skipping GitHub create for security issue "
                        f"issue_type={(webhook_type or api_type)!r} "
                        f"security_hole={event.security_hole!r}/"
                        f"{detail.get('security_hole')!r} "
                        f"visibility_reason="
                        f"{detail.get('visibility_reason')!r} "
                        f"{event.gitcode_repo}#{event.gitcode_issue_number}",
                    )
                    return "skip", detail, detail_loaded
            elif (
                not webhook_type
                and not webhook_hole_known
                and self._config.skip_issue_types
            ):
                # Cannot verify type/hole; refuse create rather than leak a
                # security issue during a transient GitCode outage.
                log(
                    "bot3",
                    "deferring GitHub create until security lookup succeeds "
                    f"{event.gitcode_repo}#{event.gitcode_issue_number}",
                )
                return "defer", None, False
        return "ok", detail, detail_loaded

    def _create_issue(
        self,
        event: IssueEvent,
        github_repo: str,
        *,
        gitcode_detail: dict[str, Any] | None = None,
        gitcode_detail_loaded: bool = False,
    ) -> IssueMapping:
        # Callers must pre-check via ``_prepare_issue_create`` (may API-fetch).
        # Guard here only when the webhook already carried a security signal.
        if is_security_issue(
            issue_type=event.issue_type,
            skip_types=self._config.skip_issue_types,
            security_hole=event.security_hole,
        ):
            raise RuntimeError(
                f"refusing to create GitHub issue for security issue "
                f"{event.gitcode_repo}#{event.gitcode_issue_number} "
                f"issue_type={event.issue_type!r} "
                f"security_hole={event.security_hole!r}"
            )
        lock = _issue_create_lock(
            event.gitcode_repo,
            event.gitcode_issue_number,
            self._config.mirror_map,
        )
        with lock:
            mapping, _, ambiguous_recovery = self._get_or_recover(event, github_repo)
            if ambiguous_recovery:
                raise RuntimeError("ambiguous recovery match during issue create")
            if mapping is not None:
                # Another thread (or prior event) already created the mirror.
                # Apply THIS event's fields when it carries a real signal —
                # otherwise an empty IssueOpened can wipe a concurrent
                # IssueUpdated that already set labels/priority/type.
                if (
                    isinstance(event, (IssueOpened, IssueUpdated))
                    and self._event_has_field_signal(event)
                ):
                    self._update_issue(event, mapping)
                return mapping

            initial_body = self._render_body(
                event, github_repo, github_issue_number=0
            )
            created = self._client.create_issue(
                github_repo, event.title, initial_body
            )
            number = int(created["number"])
            mapping = IssueMapping(
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_issue_id=event.gitcode_issue_id,
                github_repo=github_repo,
                github_issue_number=number,
                github_issue_node_id=str(
                    created.get("node_id") or created.get("id") or ""
                ),
            )
            self._persist_mapping(mapping)
            self._update_issue_resilient(
                github_repo,
                number,
                body=self._render_body(
                    event, github_repo, github_issue_number=number
                ),
                **self._field_kwargs(event),
            )
            self._set_issue_sync_meta(event, github_repo=github_repo)
            if self._gitcode_is_closed(event):
                self._client.close_issue(github_repo, number)
                self._state.set_issue_closed(
                    event.gitcode_repo, event.gitcode_issue_number, closed=True
                )
            self._enrich_from_gitcode(
                event,
                mapping,
                gitcode_detail=gitcode_detail,
                gitcode_detail_loaded=gitcode_detail_loaded,
            )
            return mapping

    def _enrich_from_gitcode(
        self,
        event: IssueEvent,
        mapping: IssueMapping,
        *,
        gitcode_detail: dict[str, Any] | None = None,
        gitcode_detail_loaded: bool = False,
    ) -> None:
        """Best-effort enrichment from the GitCode API after first create.

        Issue ``open`` webhooks often omit labels/priority/type. Prefer a
        prefetched detail from ``_prepare_issue_create`` so create paths only
        pay one ``get_issue``. Comment history backfill is opt-in
        (``enable_comment_backfill``). Failures never roll back the
        already-created GitHub issue.
        """
        if self._gitcode_client is None:
            return
        self._enrich_issue_fields(
            event,
            mapping,
            gitcode_detail=gitcode_detail,
            gitcode_detail_loaded=gitcode_detail_loaded,
        )
        if self._config.enable_comment_backfill:
            self._backfill_comments(event, mapping)

    def _enrich_issue_fields(
        self,
        event: IssueEvent,
        mapping: IssueMapping,
        *,
        gitcode_detail: dict[str, Any] | None = None,
        gitcode_detail_loaded: bool = False,
    ) -> None:
        if gitcode_detail_loaded:
            detail = gitcode_detail
        else:
            detail = self._try_fetch_gitcode_issue(event)
        if not isinstance(detail, dict) or not detail:
            return

        labels = _labels_from_detail(detail)
        # Prefer *_detail.title over bare numeric codes (priority:4 ≠ "一般").
        priority = _field_text_from_detail(detail, "priority_detail", "priority")
        issue_type = _field_text_from_detail(
            detail, "issue_type_detail", "issue_type"
        )
        gh_labels, native_type = github_issue_fields(
            labels=labels, priority=priority, issue_type=issue_type
        )
        kwargs: dict[str, Any] = {}
        if gh_labels is not None:
            kwargs["labels"] = gh_labels
        if native_type is not None:
            kwargs["type"] = native_type
        log(
            "bot3",
            "gitcode enrich fields "
            f"gitcode_issue={event.gitcode_issue_number} "
            f"raw_labels={labels!r} raw_priority={priority!r} "
            f"raw_issue_type={issue_type!r} "
            f"github_labels={kwargs.get('labels')!r} "
            f"github_type={kwargs.get('type')!r}",
            verbose=True,
        )
        if kwargs:
            try:
                self._update_issue_resilient(
                    mapping.github_repo, mapping.github_issue_number, **kwargs
                )
            except Exception as exc:  # noqa: BLE001 - best-effort enrichment
                log(
                    "bot3",
                    "gitcode enrich field update failed "
                    f"{mapping.github_repo}#{mapping.github_issue_number}: {exc}",
                )
        if _detail_is_closed(detail) and not self._gitcode_is_closed(event):
            try:
                self._client.close_issue(
                    mapping.github_repo, mapping.github_issue_number
                )
                self._state.set_issue_closed(
                    mapping.gitcode_repo, mapping.gitcode_issue_number, closed=True
                )
            except Exception as exc:  # noqa: BLE001 - best-effort enrichment
                log(
                    "bot3",
                    "gitcode enrich close failed "
                    f"{mapping.github_repo}#{mapping.github_issue_number}: {exc}",
                )

    def _backfill_comments(self, event: IssueEvent, mapping: IssueMapping) -> None:
        try:
            comments = self._gitcode_client.list_issue_comments(
                event.gitcode_repo, event.gitcode_issue_number
            )
        except Exception as exc:  # noqa: BLE001 - best-effort enrichment
            log(
                "bot3",
                f"gitcode comment history fetch failed gitcode_repo="
                f"{event.gitcode_repo} gitcode_issue={event.gitcode_issue_number}: "
                f"{exc}",
            )
            return

        created = 0
        for raw in sorted(comments, key=_comment_sort_key):
            comment_id = _string(raw.get("id")).strip()
            body = _string(raw.get("body"))
            if not comment_id or not body.strip():
                continue
            if denylist_block_reason(body):
                continue
            if self._state.get_comment(
                event.gitcode_repo, event.gitcode_issue_number, comment_id
            ):
                continue
            comment_url = _comment_html_url(raw, event, comment_id)
            github_comment_id, ambiguous = _find_github_comment_match(
                self._client,
                mapping.github_repo,
                mapping.github_issue_number,
                event.gitcode_repo,
                event.gitcode_issue_number,
                comment_id,
                comment_url,
                self._config.mirror_map,
            )
            if ambiguous:
                continue
            rendered = format_github_comment_body(
                body=body,
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_comment_id=comment_id,
                gitcode_comment_url=comment_url,
                gitcode_author=_comment_author(raw),
            )
            try:
                if github_comment_id is None:
                    result = self._client.create_comment(
                        mapping.github_repo, mapping.github_issue_number, rendered
                    )
                    github_comment_id = int(result["id"])
                    created += 1
            except Exception as exc:  # noqa: BLE001 - best-effort per comment
                log(
                    "bot3",
                    "gitcode backfill comment failed "
                    f"gitcode_comment_id={comment_id} "
                    f"{mapping.github_repo}#{mapping.github_issue_number}: {exc}",
                )
                continue
            self._persist_comment_mapping(
                CommentMapping(
                    gitcode_repo=event.gitcode_repo,
                    gitcode_issue_number=event.gitcode_issue_number,
                    gitcode_comment_id=comment_id,
                    github_repo=mapping.github_repo,
                    github_issue_number=mapping.github_issue_number,
                    github_comment_id=github_comment_id,
                )
            )
        if created:
            log(
                "bot3",
                "gitcode backfilled comments "
                f"gitcode_repo={event.gitcode_repo} "
                f"gitcode_issue={event.gitcode_issue_number} count={created}",
                verbose=True,
            )

    @staticmethod
    def _event_has_field_signal(event: IssueEvent) -> bool:
        """True when the event carries labels/priority/type worth applying."""
        if event.priority is not None or event.issue_type is not None:
            return True
        return bool(event.labels)

    @staticmethod
    def _gitcode_is_closed(event: IssueEvent) -> bool:
        if isinstance(event, IssueClosed):
            return True
        if isinstance(event, IssueReopened):
            return False
        return event.gitcode_closed

    def _update_issue(self, event: IssueEvent, mapping: IssueMapping) -> str:
        """Mirror a GitCode issue edit to GitHub, skipping our own bounce.

        Full echo (``is_edit_echo``): body matches ``gitcode_body_hash`` and
        ``last_write_source=gitcode`` — skip title/body; fields may still sync.

        Body known but not a full echo (stale webhook after a GitHub-side write):
        skip body rewrite so GH link style is preserved; sync title only when
        ``title_hash`` differs (no extra write when the title is unchanged).
        """
        inbound_hash = hash_user_body(event.body)
        body_known = is_side_body_known(
            inbound_hash=inbound_hash,
            side_body_hash=mapping.gitcode_body_hash or None,
        )
        full_echo = is_edit_echo(
            inbound_hash=inbound_hash,
            stored_hash=mapping.body_hash or None,
            last_write_source=mapping.last_write_source or None,
            inbound_side="gitcode",
            side_body_hash=mapping.gitcode_body_hash or None,
        )
        field_kwargs = self._inbound_field_patch(mapping, event)
        if full_echo or body_known:
            patch: dict[str, Any] = {}
            # Body is known (echo or stale rewrite) — never rewrite body, but
            # still sync title when it actually changed.
            inbound_title_hash = hash_title(event.title)
            if inbound_title_hash != (mapping.title_hash or ""):
                patch["title"] = event.title
            patch.update(field_kwargs)
            if not patch:
                return "skipped"
            self._apply_github_issue_patch(
                mapping.github_repo,
                mapping.github_issue_number,
                patch,
            )
            if field_kwargs:
                self._remember_forward_fields(event, field_kwargs)
            if "title" in patch:
                self._state.set_issue_title_meta(
                    event.gitcode_repo,
                    event.gitcode_issue_number,
                    title_hash=hash_title(event.title),
                    last_write_source="github",
                    last_write_at=datetime.now(timezone.utc).isoformat(),
                )
                self._state.save()
            return "updated"
        self._apply_github_issue_patch(
            mapping.github_repo,
            mapping.github_issue_number,
            {
                "title": event.title,
                "body": self._render_body(
                    event,
                    mapping.github_repo,
                    github_issue_number=mapping.github_issue_number,
                ),
                **field_kwargs,
            },
        )
        self._set_issue_sync_meta(event, github_repo=mapping.github_repo)
        if field_kwargs:
            self._remember_forward_fields(event, field_kwargs)
        if event.gitcode_issue_id and not mapping.gitcode_issue_id:
            mapping.gitcode_issue_id = event.gitcode_issue_id
            self._persist_mapping(mapping)
        return "updated"

    def _inbound_field_patch(
        self, mapping: IssueMapping, event: IssueEvent
    ) -> dict[str, Any]:
        """Labels/type to apply, or ``{}`` when this webhook is a field echo/storm."""
        if not self._event_has_field_signal(event):
            return {}
        kwargs = _restrict_to_changed_fields(self._field_kwargs(event), event)
        if not kwargs:
            return {}
        inbound_fp = issue_field_fingerprint(
            labels=list(event.labels) if event.labels is not None else None,
            priority=event.priority,
            issue_type=event.issue_type,
        )
        if mapping.field_hash and inbound_fp == mapping.field_hash:
            # Reverse create fingerprints GitHub ordinary names only. A later
            # SIG add lands on GitHub without refreshing that hash, so a GitCode
            # unlabeled of the SIG looks like the create echo. A reported
            # label change must still fall through (storm hatch or replace).
            if not _reports_label_change(event):
                return {}
        use_hatch = self._recent_field_write(
            mapping, within_seconds=60
        ) or (
            _reports_label_change(event)
            and self._label_snapshot_misses_seed(mapping, event)
        )
        if use_hatch:
            # The window stays shut for type/priority: GitCode reports its own
            # defaults as a real change right after our create and would undo
            # what we just wrote (#3052). A reported label change that carries
            # ordinary labels is an addition by their SIG bot instead — on
            # GitCode #1651 it arrived ~1s after the create, and suppressing
            # it meant sig/sig-agent-core never reached GH #853.
            #
            # Add, do not replace: GitHub ``labels`` is a full set, and
            # ``priority/*`` is folded into that set. Replacing would write
            # GitCode's still-default 未指定 over an existing priority/major.
            # Still DELETE GitCode-originated extras (SIG) that this unlabeled
            # dropped — never delete reverse-create seed names.
            # A SIG-only snapshot after the window is the same incomplete
            # shape: do not PUT-replace it over seed names, and do not extras
            # DELETE: seed only records create-time names, so a post-create
            # GitHub name GitCode still has would look like an extra.
            if "labels" in kwargs and _reports_label_change(event):
                patch: dict[str, Any] = {}
                if event.labels:
                    ordinary = _ordinary_github_labels(kwargs["labels"])
                    if ordinary:
                        patch["add_labels"] = ordinary
                if not self._label_snapshot_misses_seed(mapping, event):
                    to_remove = self._storm_labels_to_remove(mapping, event)
                    if to_remove:
                        patch["remove_labels"] = to_remove
                if patch:
                    return patch
            return {}
        return kwargs

    def _storm_labels_to_remove(
        self, mapping: IssueMapping, event: IssueEvent
    ) -> list[str]:
        """GitCode-originated names on GitHub that this unlabeled dropped.

        Empty snapshots do not wipe anything (#1649). Seed names from reverse
        create stay: a queued webhook may simply not have seen them yet.
        """
        if not event.labels:
            return []
        seed = {name.strip() for name in (mapping.reverse_seed_labels or ()) if name.strip()}
        if not seed:
            # Without seed we cannot tell GitHub-originated names from SIG.
            return []
        inbound = set(_ordinary_github_labels(list(event.labels)))
        current = self._client.get_issue_labels(
            mapping.github_repo, mapping.github_issue_number
        )
        extras: list[str] = []
        for name in current:
            if not name or name.startswith(PRIORITY_LABEL_PREFIX):
                continue
            if name in inbound or name in seed:
                continue
            extras.append(name)
        return extras

    def _label_snapshot_misses_seed(
        self, mapping: IssueMapping, event: IssueEvent
    ) -> bool:
        """True when inbound ordinary names do not cover reverse-create labels."""
        seed = {
            name.strip()
            for name in (mapping.reverse_seed_labels or ())
            if name.strip()
        }
        if not seed:
            return False
        inbound = set(_ordinary_github_labels(list(event.labels or ())))
        return not seed.issubset(inbound)

    def _remember_forward_fields(
        self, event: IssueEvent, field_kwargs: dict[str, Any]
    ) -> None:
        """Keep field_hash aligned with a snapshot we actually applied as a set."""
        applied = {
            key
            for key in field_kwargs
            if key not in {"add_labels", "remove_labels", "priority_label"}
        }
        if not applied:
            return
        self._state.set_issue_field_hash(
            event.gitcode_repo,
            event.gitcode_issue_number,
            issue_field_fingerprint(
                labels=list(event.labels) if event.labels is not None else None,
                priority=event.priority,
                issue_type=event.issue_type,
            ),
        )
        self._state.save()

    @staticmethod
    def _recent_field_write(mapping: IssueMapping, *, within_seconds: float) -> bool:
        # Only field_write_at — not last_write_at — so a body write (create/edit)
        # does not suppress a follow-up field-bearing webhook as a false "storm".
        raw = (mapping.field_write_at or "").strip()
        if not raw:
            return False
        try:
            written = datetime.fromisoformat(raw)
        except ValueError:
            return False
        if written.tzinfo is None:
            written = written.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - written).total_seconds()
        return 0 <= age <= within_seconds

    def _apply_github_issue_patch(
        self, repo: str, number: int, kwargs: dict[str, Any]
    ) -> None:
        """Apply a GitHub issue patch.

        ``add_labels``, ``remove_labels``, and ``priority_label`` are
        non-destructive: none replaces the GitHub label set the way ``labels``
        does.
        """
        pseudo = {"add_labels", "remove_labels", "priority_label"}
        add_labels = kwargs.get("add_labels")
        remove_labels = kwargs.get("remove_labels")
        priority_label = kwargs.get("priority_label")
        patch = {key: value for key, value in kwargs.items() if key not in pseudo}
        if patch:
            self._update_issue_resilient(repo, number, **patch)
        if add_labels:
            self._client.add_labels(repo, number, add_labels)
        for name in remove_labels or []:
            self._client.remove_label(repo, number, name)
        if priority_label:
            self._sync_priority_label(repo, number, priority_label)

    def _sync_priority_label(self, repo: str, number: int, label: str) -> None:
        """Replace the issue's ``priority/*`` label, keeping every other label."""
        current = self._client.get_issue_labels(repo, number)
        keep = [
            name for name in current if not name.startswith(PRIORITY_LABEL_PREFIX)
        ]
        if len(keep) + 1 == len(current) and label in current:
            return
        self._update_issue_resilient(repo, number, labels=[*keep, label])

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
                verbose=True,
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
        # Field dumps are verbose-only; missing types still show on action= lines.
        log(
            "bot3",
            "fields "
            f"raw_labels={event.labels!r} raw_priority={event.priority!r} "
            f"raw_issue_type={event.issue_type!r} "
            f"github_labels={kwargs.get('labels')!r} "
            f"github_type={kwargs.get('type')!r}",
            verbose=True,
        )
        return kwargs

    def _github_user_body(self, body: str, github_repo: str) -> str:
        return self._rewriter.gitcode_to_github(
            normalize_user_body(body), github_repo=github_repo
        )

    def _render_body(
        self,
        event: IssueEvent,
        github_repo: str,
        *,
        github_issue_number: int,
        user_body: str | None = None,
    ) -> str:
        body = (
            user_body
            if user_body is not None
            else self._github_user_body(event.body, github_repo)
        )
        return format_github_issue_body(
            body=body,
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
        # Checkpoint immediately: API may already have succeeded; survive crash
        # before _finish (mapping + security_sync_halted must hit disk).
        self._state.save()

    def _persist_comment_mapping(self, mapping: CommentMapping) -> None:
        self._state.put_comment(mapping)
        self._state.save()

    @staticmethod
    def _parse_issue_meta(body: str) -> dict[str, str] | None:
        try:
            return parse_issue_meta(body)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_comment_meta(body: str) -> dict[str, str] | None:
        try:
            return parse_comment_meta(body)
        except (TypeError, ValueError):
            return None

    def _handle_gitcode_create_echo(
        self,
        event: IssueEvent,
        github_repo: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> str | None:
        """Skip GitHub create when this GitCode issue was opened by reverse sync.

        GitCode ``opened`` webhooks often omit the HTML meta block. If ``detail``
        is the GET /issues payload, parse its body as a fallback.
        """
        meta = self._parse_issue_meta(event.body)
        if not is_create_echo(
            meta_source=(meta or {}).get("source"), inbound_side="gitcode"
        ):
            meta = self._parse_issue_meta(self._detail_body(detail))
        if not is_create_echo(
            meta_source=(meta or {}).get("source"), inbound_side="gitcode"
        ):
            return None
        if self._recover_issue_create_echo(event, github_repo, meta):
            return self._finish(event, "recovered", "recovered create-echo mapping")
        return self._finish(event, "skipped", "invalid create-echo metadata")

    @staticmethod
    def _detail_body(detail: dict[str, Any] | None) -> str:
        if not detail:
            return ""
        body = detail.get("body") or detail.get("description") or ""
        return body if isinstance(body, str) else str(body)

    def _recover_issue_create_echo(
        self, event: IssueEvent, github_repo: str, meta: dict[str, str] | None
    ) -> bool:
        if not meta:
            return False
        try:
            github_issue_number = int(meta["github_issue_number"])
            gitcode_issue_number = int(meta["gitcode_issue_number"])
        except (KeyError, TypeError, ValueError):
            return False
        if (
            meta.get("github_repo", "").strip() != github_repo
            or meta.get("gitcode_repo", "").strip() != event.gitcode_repo
            or github_issue_number <= 0
            or gitcode_issue_number != event.gitcode_issue_number
        ):
            return False
        if self._state.get_issue(event.gitcode_repo, event.gitcode_issue_number):
            return True
        self._persist_mapping(
            IssueMapping(
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_issue_id=event.gitcode_issue_id,
                github_repo=github_repo,
                github_issue_number=github_issue_number,
            )
        )
        return True

    def _recover_comment_create_echo(
        self,
        event: IssueCommentCreated,
        github_repo: str,
        meta: dict[str, str] | None,
    ) -> bool:
        parent = self._state.get_issue(event.gitcode_repo, event.gitcode_issue_number)
        if parent is None:
            issue_meta = self._parse_issue_meta(event.body)
            if not self._recover_issue_create_echo(event, github_repo, issue_meta):
                return False
            parent = self._state.get_issue(
                event.gitcode_repo, event.gitcode_issue_number
            )
        if not meta:
            return False
        try:
            github_issue_number = int(meta["github_issue_number"])
            github_comment_id = int(meta["github_comment_id"])
            gitcode_issue_number = int(meta["gitcode_issue_number"])
        except (KeyError, TypeError, ValueError):
            return False
        if (
            parent is None
            or meta.get("github_repo", "").strip() != github_repo
            or meta.get("gitcode_repo", "").strip() != event.gitcode_repo
            or github_issue_number != parent.github_issue_number
            or github_comment_id <= 0
            or gitcode_issue_number != event.gitcode_issue_number
            or meta.get("gitcode_comment_id", "").strip() != event.gitcode_comment_id
        ):
            return False
        if self._state.get_comment(
            event.gitcode_repo, event.gitcode_issue_number, event.gitcode_comment_id
        ):
            return True
        self._persist_comment_mapping(
            CommentMapping(
                gitcode_repo=event.gitcode_repo,
                gitcode_issue_number=event.gitcode_issue_number,
                gitcode_comment_id=event.gitcode_comment_id,
                github_repo=github_repo,
                github_issue_number=github_issue_number,
                github_comment_id=github_comment_id,
            )
        )
        return True

    def _set_issue_sync_meta(
        self,
        event: IssueEvent,
        *,
        github_repo: str,
        user_body: str | None = None,
    ) -> None:
        rendered = (
            user_body
            if user_body is not None
            else self._github_user_body(event.body, github_repo)
        )
        self._state.set_issue_sync_meta(
            event.gitcode_repo,
            event.gitcode_issue_number,
            body_hash=hash_user_body(rendered),
            last_write_source="github",
            last_write_at=datetime.now(timezone.utc).isoformat(),
            github_body_hash=hash_user_body(rendered),
            gitcode_body_hash=hash_user_body(event.body),
            title_hash=hash_title(event.title),
        )

    def _set_comment_sync_meta(
        self,
        event: IssueCommentCreated | IssueCommentUpdated,
        *,
        github_repo: str,
        user_body: str | None = None,
    ) -> None:
        rendered = (
            user_body
            if user_body is not None
            else self._github_user_body(event.comment_body, github_repo)
        )
        self._state.set_comment_sync_meta(
            event.gitcode_repo,
            event.gitcode_issue_number,
            event.gitcode_comment_id,
            body_hash=hash_user_body(rendered),
            last_write_source="github",
            last_write_at=datetime.now(timezone.utc).isoformat(),
            github_body_hash=hash_user_body(rendered),
            gitcode_body_hash=hash_user_body(event.comment_body),
        )

    def _finish(self, event: IssueEvent, action: str, message: str) -> str:
        # Unmapped/ambiguous must not consume the delivery id: production and
        # studio may share state while only one maps the repository.
        # Deferred (transient API failure) must stay retryable via pending.
        if event.delivery_id and action not in {"unmapped", "ambiguous", "deferred"}:
            self._state.mark_delivery(event.delivery_id)
        self._state.save_if_dirty()
        log(
            "bot3",
            (
                f"action={action} event={type(event).__name__} "
                f"gitcode_repo={event.gitcode_repo} "
                f"gitcode_issue={event.gitcode_issue_number} {message}"
            ),
            verbose=action == "skipped",
        )
        return action
