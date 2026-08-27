"""GitHub issue creation synchronization into GitCode."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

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

from .field_sync import gitcode_issue_fields_from_github, issue_field_fingerprint
from .gitcode_client import create_may_have_written
from .github_events import (
    GitHubCommentCreated,
    GitHubCommentDeleted,
    GitHubCommentEdited,
    GitHubCommentEvent,
    GitHubIssueClosed,
    GitHubIssueEdited,
    GitHubIssueEvent,
    GitHubIssueLabeled,
    GitHubIssueOpened,
    GitHubIssueReopened,
    GitHubIssueTyped,
)
from .metadata import (
    format_gitcode_comment_body,
    format_gitcode_issue_body,
    parse_comment_meta,
    parse_issue_meta,
)
from .mirror import resolve_gitcode_repo
from .state import CommentMapping, IssueMapping, StateStore

_reverse_create_locks_guard = threading.Lock()
_reverse_create_locks: dict[str, threading.Lock] = {}


def _reverse_create_lock(
    github_repo: str,
    github_issue_number: int,
    mirror_map: MirrorMap | None = None,
) -> threading.Lock:
    if mirror_map is not None:
        github_repo = mirror_map.canonicalize_github(github_repo)
    key = f"{github_repo}#{int(github_issue_number)}"
    with _reverse_create_locks_guard:
        lock = _reverse_create_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _reverse_create_locks[key] = lock
        return lock


def _find_gitcode_mirror(
    client: Any,
    gitcode_repo: str,
    github_repo: str,
    github_issue_number: int,
    mirror_map: MirrorMap | None = None,
) -> tuple[int, str] | None:
    """Find an existing GitCode mirror of a GitHub issue by its hidden metadata.

    ``create_issue`` is not idempotent: a create whose response never came back
    (5xx after the write, read timeout, OOM kill) still left a mirror on
    GitCode, and a missing local mapping is not proof that it did not. Returns
    the earliest match so an already duplicated set collapses onto one issue
    instead of growing (agent-core#809).
    """
    lister = getattr(client, "list_issues", None)
    if lister is None:
        return None
    matches: list[tuple[int, str]] = []
    for candidate in lister(gitcode_repo, state="all"):
        if not isinstance(candidate, dict):
            continue
        try:
            number = int(candidate.get("number"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        body = candidate.get("body") or candidate.get("description") or ""
        if not isinstance(body, str):
            continue
        try:
            meta = parse_issue_meta(body)
        except (TypeError, ValueError):
            meta = None
        if not meta or (meta.get("source") or "").strip() != "github":
            continue
        meta_repo = (meta.get("github_repo") or "").strip()
        if not meta_repo:
            continue
        if mirror_map is not None:
            if not mirror_map.same_github(meta_repo, github_repo):
                continue
        elif meta_repo != github_repo:
            continue
        try:
            meta_number = int(meta.get("github_issue_number") or 0)
        except (TypeError, ValueError):
            continue
        if meta_number != int(github_issue_number):
            continue
        issue_id = candidate.get("id") or meta.get("gitcode_issue_id") or ""
        matches.append((number, str(issue_id)))
    if not matches:
        return None
    return min(matches, key=lambda item: item[0])


def _labels_to_write(
    event: GitHubIssueEvent, labels: list[str] | None
) -> list[str] | None:
    """Labels to PUT on GitCode, or ``None`` to leave GitCode labels alone.

    An empty list replaces *every* GitCode label. Only a GitHub ``labeled`` /
    ``unlabeled`` event actually means that; on an ``opened`` / ``edited``
    snapshot it merely says the GitHub issue carries no labels, and PUTting it
    deletes GitCode-only labels their SIG bot adds seconds after the mirror
    appears. On GitCode #1651 that removed sig/sig-agent-core one second after
    it was added, so it never reached GH #853.
    """
    if labels is None or labels:
        return labels
    return [] if isinstance(event, GitHubIssueLabeled) else None


class ReverseIssueSyncProcessor:
    """Process GitHub-native issue opens and their GitCode create echoes."""

    def __init__(self, config: Bot3Config, state: StateStore, gitcode_client: Any) -> None:
        self._config = config
        self._state = state
        self._gitcode_client = gitcode_client
        self._rewriter = BodyRewriter(
            state,
            bot1_state_file=config.bot1_state_file,
            bot4_state_file=config.bot4_state_file,
            bot0_state_file=config.bot0_state_file,
        )

    def process(self, event: GitHubIssueEvent) -> str:
        if event.delivery_id and self._state.seen_delivery(event.delivery_id):
            return self._finish(event, "skipped", "duplicate delivery")
        if event.is_pull_request:
            return self._finish(event, "skipped", "unsupported event")

        target = resolve_gitcode_repo(self._config.mirror_map, event.github_repo)
        if target is None:
            return self._finish(event, "skipped", "unmapped GitHub repository")
        gitcode_repo = target.full_name

        if isinstance(event, (GitHubCommentCreated, GitHubCommentEdited, GitHubCommentDeleted)):
            return self._process_comment(event, gitcode_repo)
        if isinstance(event, GitHubIssueOpened):
            return self._process_opened(event, gitcode_repo)
        if not isinstance(
            event,
            (
                GitHubIssueEdited,
                GitHubIssueLabeled,
                GitHubIssueTyped,
                GitHubIssueClosed,
                GitHubIssueReopened,
            ),
        ):
            return self._finish(event, "skipped", "unsupported event")
        if self._ignored_actor(event.actor_login):
            return self._finish(event, "skipped", "ignored GitHub actor")

        mapping = self._state.get_issue_by_github(
            event.github_repo, event.github_issue_number
        )
        if mapping is None and isinstance(
            event,
            (
                GitHubIssueEdited,
                GitHubIssueLabeled,
                GitHubIssueTyped,
                GitHubIssueClosed,
                GitHubIssueReopened,
            ),
        ):
            # Field/state events can arrive for pre-existing GitHub issues that
            # never had a mapping; create under the same lock as opened.
            mapping = self._ensure_issue_mapping(event, gitcode_repo)
        if mapping is None:
            return self._finish(event, "skipped", "missing issue mapping")

        if isinstance(event, (GitHubIssueEdited, GitHubIssueLabeled, GitHubIssueTyped)):
            return self._update_issue(event, mapping)
        return self._sync_state(event, mapping)

    def _ensure_issue_mapping(
        self, event: GitHubIssueEvent, gitcode_repo: str
    ) -> IssueMapping | None:
        lock = _reverse_create_lock(
            event.github_repo, event.github_issue_number, self._config.mirror_map
        )
        with lock:
            mapping = self._state.get_issue_by_github(
                event.github_repo, event.github_issue_number
            )
            if mapping is not None:
                return mapping
            self._create_issue(event, gitcode_repo, finish=False)
            return self._state.get_issue_by_github(
                event.github_repo, event.github_issue_number
            )

    def _process_comment(self, event: GitHubCommentEvent, gitcode_repo: str) -> str:
        if isinstance(event, GitHubCommentDeleted):
            return self._delete_comment(event)

        parent = self._ensure_comment_parent(event, gitcode_repo)
        if parent is None:
            return self._finish(event, "skipped", "missing parent issue mapping")

        if isinstance(event, GitHubCommentCreated):
            meta = self._parse_comment_meta(event.comment_body)
            if is_create_echo(
                meta_source=(meta or {}).get("source"), inbound_side="github"
            ):
                return self._finish(event, "skipped", "create echo")

        if self._ignored_actor(event.actor_login):
            return self._finish(event, "skipped", "ignored GitHub actor")

        mapping = self._state.get_comment_by_github(
            event.github_repo, event.github_comment_id
        )
        if isinstance(event, GitHubCommentCreated):
            if mapping is not None:
                return self._finish(event, "skipped", "existing comment mapping")
            return self._create_comment(event, parent)

        if mapping is None:
            return self._finish(event, "skipped", "missing comment mapping")
        return self._update_comment(event, mapping)

    def _delete_comment(self, event: GitHubCommentDeleted) -> str:
        if not self._config.enable_reverse_state_sync:
            return self._finish(
                event, "skipped", "reverse comment delete disabled"
            )
        if self._ignored_actor(event.actor_login):
            return self._finish(event, "skipped", "ignored GitHub actor")
        mapping = self._state.get_comment_by_github(
            event.github_repo, event.github_comment_id
        )
        if mapping is None:
            return self._finish(event, "skipped", "missing comment mapping")
        try:
            comment_id = int(mapping.gitcode_comment_id)
        except (TypeError, ValueError):
            return self._finish(event, "skipped", "invalid gitcode comment id")
        self._gitcode_client.delete_issue_comment(
            mapping.gitcode_repo, comment_id
        )
        self._state.delete_comment(
            mapping.gitcode_repo,
            mapping.gitcode_issue_number,
            mapping.gitcode_comment_id,
        )
        return self._finish(event, "deleted", "deleted GitCode comment")

    def _ensure_comment_parent(
        self, event: GitHubCommentEvent, gitcode_repo: str
    ) -> IssueMapping | None:
        mapping = self._state.get_issue_by_github(
            event.github_repo, event.github_issue_number
        )
        if mapping is not None:
            return mapping

        meta = self._parse_meta(event.body)
        if is_create_echo(meta_source=(meta or {}).get("source"), inbound_side="github"):
            self._recover_mapping(event, gitcode_repo, meta)
        else:
            self._create_issue(event, gitcode_repo, finish=False)
        return self._state.get_issue_by_github(
            event.github_repo, event.github_issue_number
        )

    def _create_comment(self, event: GitHubCommentCreated, parent: IssueMapping) -> str:
        user_body = self._gitcode_user_body(event.comment_body, event.github_repo)
        created = self._gitcode_client.create_issue_comment(
            parent.gitcode_repo,
            parent.gitcode_issue_number,
            self._render_comment_body(event, parent, user_body=user_body),
        )
        try:
            gitcode_comment_id = str(int(created["id"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("GitCode create response missing comment id") from exc
        mapping = CommentMapping(
            gitcode_repo=parent.gitcode_repo,
            gitcode_issue_number=parent.gitcode_issue_number,
            gitcode_comment_id=gitcode_comment_id,
            github_repo=event.github_repo,
            github_issue_number=event.github_issue_number,
            github_comment_id=event.github_comment_id,
        )
        self._state.put_comment(mapping)
        self._state.set_comment_sync_meta(
            parent.gitcode_repo,
            parent.gitcode_issue_number,
            gitcode_comment_id,
            body_hash=hash_user_body(user_body),
            last_write_source="gitcode",
            last_write_at=datetime.now(timezone.utc).isoformat(),
            github_body_hash=hash_user_body(event.comment_body),
            gitcode_body_hash=hash_user_body(user_body),
        )
        self._state.save()
        self._gitcode_client.update_issue_comment(
            parent.gitcode_repo,
            int(gitcode_comment_id),
            self._render_comment_body(event, parent, mapping, user_body=user_body),
        )
        return self._finish(event, "created", "created GitCode comment")

    def _update_comment(self, event: GitHubCommentEdited, mapping: CommentMapping) -> str:
        inbound_hash = hash_user_body(event.comment_body)
        if is_side_body_known(
            inbound_hash=inbound_hash,
            side_body_hash=mapping.github_body_hash or None,
        ) or is_edit_echo(
            inbound_hash=inbound_hash,
            stored_hash=mapping.body_hash or None,
            last_write_source=mapping.last_write_source or None,
            inbound_side="github",
            side_body_hash=mapping.github_body_hash or None,
        ):
            return self._finish(event, "skipped", "edit echo")

        user_body = self._gitcode_user_body(event.comment_body, event.github_repo)
        self._gitcode_client.update_issue_comment(
            mapping.gitcode_repo,
            int(mapping.gitcode_comment_id),
            self._render_comment_body(event, None, mapping, user_body=user_body),
        )
        self._state.set_comment_sync_meta(
            mapping.gitcode_repo,
            mapping.gitcode_issue_number,
            mapping.gitcode_comment_id,
            body_hash=hash_user_body(user_body),
            last_write_source="gitcode",
            last_write_at=datetime.now(timezone.utc).isoformat(),
            github_body_hash=hash_user_body(event.comment_body),
            gitcode_body_hash=hash_user_body(user_body),
        )
        return self._finish(event, "updated", "updated GitCode comment")

    def _process_opened(
        self, event: GitHubIssueOpened, gitcode_repo: str
    ) -> str:
        meta = self._parse_meta(event.body)
        if is_create_echo(meta_source=(meta or {}).get("source"), inbound_side="github"):
            if self._state.get_issue_by_github(
                event.github_repo, event.github_issue_number
            ) is None and self._recover_mapping(event, gitcode_repo, meta):
                return self._finish(event, "recovered", "recovered create-echo mapping")
            return self._finish(event, "skipped", "create echo")

        lock = _reverse_create_lock(
            event.github_repo, event.github_issue_number, self._config.mirror_map
        )
        with lock:
            if self._state.get_issue_by_github(
                event.github_repo, event.github_issue_number
            ):
                return self._finish(
                    event, "skipped", "existing issue mapping; update deferred"
                )
            return self._create_issue(event, gitcode_repo)

    def _ignored_actor(self, actor_login: str) -> bool:
        actor = actor_login.strip()
        return bool(actor) and (
            actor == self._config.github_app_bot_login
            or actor in self._config.ignore_github_actors
        )

    def _update_issue(self, event: GitHubIssueEvent, mapping: IssueMapping) -> str:
        inbound_hash = hash_user_body(event.body)
        # Label/type events are field-only changes: they must never be gated
        # by the body hash (payload carries an unchanged body), otherwise
        # human label/type edits on GitHub are silently dropped as a false edit-echo.
        field_only = isinstance(event, (GitHubIssueLabeled, GitHubIssueTyped))
        body_known = is_side_body_known(
            inbound_hash=inbound_hash,
            side_body_hash=mapping.github_body_hash or None,
        )
        full_echo = (not field_only) and is_edit_echo(
            inbound_hash=inbound_hash,
            stored_hash=mapping.body_hash or None,
            last_write_source=mapping.last_write_source or None,
            inbound_side="github",
            side_body_hash=mapping.github_body_hash or None,
        )
        # Full echo with unchanged title: skip entirely (no extra writes).
        # Full echo / body-known with a new title: sync title only (no body rewrite).
        inbound_title_hash = hash_title(event.title)
        title_unchanged = inbound_title_hash == (mapping.title_hash or "")
        if full_echo and title_unchanged:
            return self._finish(event, "skipped", "edit echo")

        raw_labels = list(event.labels) if event.labels is not None else None
        labels, issue_type, priority = gitcode_issue_fields_from_github(
            labels=raw_labels, issue_type=event.issue_type
        )
        labels = _labels_to_write(event, labels)
        # Documented GitCode Issue PATCH does not reliably accept comma-joined
        # ``labels`` (often 400 with "at least one parameter must be provided").
        # ``update_issue(..., labels=)`` routes labels through PUT .../labels.
        # ``labels is None`` means leave GitCode labels untouched (e.g. priority-
        # only snapshots, or webhook omitted the labels field).
        primary: dict[str, Any] = {}
        user_body: str | None = None
        title_only = False
        if labels is not None:
            primary["labels"] = self._ensure_labels(mapping.gitcode_repo, labels)
        if not field_only:
            if body_known or full_echo:
                inbound_title_hash = hash_title(event.title)
                if inbound_title_hash != (mapping.title_hash or ""):
                    primary["title"] = event.title
                    title_only = True
            else:
                user_body = self._gitcode_user_body(event.body, event.github_repo)
                primary["title"] = event.title
                primary["body"] = self._render_body(
                    event, mapping.gitcode_repo, mapping, user_body=user_body
                )
        if primary:
            self._gitcode_client.update_issue(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                **primary,
            )
        self._apply_type_priority_best_effort(
            mapping.gitcode_repo,
            mapping.gitcode_issue_number,
            issue_type=issue_type,
            priority=priority,
        )
        field_hash = issue_field_fingerprint(
            labels=labels, priority=priority, issue_type=issue_type
        )
        # Field-only must not rewrite body_hash. Still record field_hash + a
        # fresh last_write_at so forward sync can suppress echo storms.
        if not field_only and user_body is not None:
            self._state.set_issue_sync_meta(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                body_hash=hash_user_body(user_body),
                last_write_source="gitcode",
                last_write_at=datetime.now(timezone.utc).isoformat(),
                field_hash=field_hash,
                github_body_hash=hash_user_body(event.body),
                gitcode_body_hash=hash_user_body(user_body),
                title_hash=hash_title(event.title),
            )
        elif not field_only and title_only:
            self._state.set_issue_title_meta(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                title_hash=hash_title(event.title),
                last_write_source="gitcode",
                last_write_at=datetime.now(timezone.utc).isoformat(),
            )
            self._state.set_issue_field_hash(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                field_hash,
                touch_reverse_write=True,
            )
            self._state.save()
        else:
            self._state.set_issue_field_hash(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                field_hash,
                touch_reverse_write=True,
            )
            self._state.save()
        if not field_only and not primary and user_body is None and not title_only:
            return self._finish(event, "skipped", "edit echo")
        return self._finish(event, "updated", "updated GitCode issue")

    def _sync_state(self, event: GitHubIssueEvent, mapping: IssueMapping) -> str:
        state = "closed" if isinstance(event, GitHubIssueClosed) else "open"
        if not self._config.enable_reverse_state_sync:
            verb = "closed" if state == "closed" else "reopened"
            # Embed create-echo style meta (source: github, no comment id) so the
            # forward processor recognizes this notification as an echo and does
            # not re-mirror it back to GitHub as fresh user content. Duplicate
            # notifications on webhook redelivery are prevented by the delivery-id
            # guard at the top of ``process``.
            note = format_gitcode_comment_body(
                body=f"GitHub issue {event.github_repo}#{event.github_issue_number} was {verb}.",
                github_repo=event.github_repo,
                github_issue_number=event.github_issue_number,
                github_comment_id="",
                gitcode_repo=mapping.gitcode_repo,
                gitcode_issue_number=mapping.gitcode_issue_number,
                github_author=event.actor_login,
            )
            self._gitcode_client.create_issue_comment(
                mapping.gitcode_repo,
                mapping.gitcode_issue_number,
                note,
            )
            return self._finish(event, "notified", "state sync disabled")

        self._gitcode_client.update_issue(
            mapping.gitcode_repo, mapping.gitcode_issue_number, state=state
        )
        self._state.set_issue_closed(
            mapping.gitcode_repo,
            mapping.gitcode_issue_number,
            closed=state == "closed",
        )
        return self._finish(event, "updated", f"set GitCode issue state to {state}")

    @staticmethod
    def _parse_meta(body: str) -> dict[str, str] | None:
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

    def _recover_mapping(
        self,
        event: GitHubIssueEvent,
        gitcode_repo: str,
        meta: dict[str, str] | None,
    ) -> bool:
        if not meta:
            return False
        try:
            github_number = int(meta["github_issue_number"])
            gitcode_number = int(meta["gitcode_issue_number"])
        except (KeyError, TypeError, ValueError):
            return False
        github_repo = meta.get("github_repo", "").strip()
        meta_gitcode_repo = meta.get("gitcode_repo", "").strip()
        if (
            not github_repo
            or not meta_gitcode_repo
            or github_number <= 0
            or gitcode_number <= 0
        ):
            return False
        mirror_map = self._config.mirror_map
        if not (
            mirror_map.same_github(github_repo, event.github_repo)
            and github_number == event.github_issue_number
            and mirror_map.same_gitcode(meta_gitcode_repo, gitcode_repo)
        ):
            log(
                "bot3",
                "reverse create-echo metadata does not match inbound issue "
                f"github_repo={event.github_repo} github_issue={event.github_issue_number} "
                f"gitcode_repo={gitcode_repo}",
            )
            return False
        self._state.put_issue(
            IssueMapping(
                gitcode_repo=meta_gitcode_repo,
                gitcode_issue_number=gitcode_number,
                gitcode_issue_id=meta.get("gitcode_issue_id", ""),
                github_repo=event.github_repo,
                github_issue_number=github_number,
            )
        )
        # put_issue refuses to take a mirror away from another GitHub issue;
        # claiming recovery then would hide the conflict.
        if self._state.get_issue_by_github(event.github_repo, github_number) is None:
            return False
        self._state.save()
        return True

    def _adopt_existing_gitcode_mirror(
        self, event: GitHubIssueEvent, gitcode_repo: str
    ) -> IssueMapping | None:
        """Persist and return a mapping for a mirror GitCode already holds."""
        found = _find_gitcode_mirror(
            self._gitcode_client,
            gitcode_repo,
            event.github_repo,
            event.github_issue_number,
            self._config.mirror_map,
        )
        if found is None:
            return None
        gitcode_number, gitcode_issue_id = found
        mapping = IssueMapping(
            gitcode_repo=gitcode_repo,
            gitcode_issue_number=gitcode_number,
            gitcode_issue_id=gitcode_issue_id,
            github_repo=event.github_repo,
            github_issue_number=event.github_issue_number,
        )
        self._state.put_issue(mapping)
        # The mirror can already belong to another GitHub issue, in which case
        # put_issue refuses the rebind. Reporting success then would leave this
        # issue unmapped forever, so confirm the binding landed.
        stored = self._state.get_issue_by_github(
            event.github_repo, event.github_issue_number
        )
        if stored is None:
            return None
        self._state.save()
        log(
            "bot3",
            f"reverse adopted existing GitCode mirror {gitcode_repo}#{gitcode_number} "
            f"for {event.github_repo}#{event.github_issue_number}",
        )
        return stored

    def _clear_create_inflight(self, event: GitHubIssueEvent) -> None:
        self._state.clear_reverse_create_inflight(
            event.github_repo, event.github_issue_number
        )
        self._state.save()

    def _create_issue(
        self, event: GitHubIssueEvent, gitcode_repo: str, *, finish: bool = True
    ) -> str:
        scanned = self._state.has_reverse_create_inflight(
            event.github_repo, event.github_issue_number
        )
        if scanned and self._adopt_existing_gitcode_mirror(event, gitcode_repo) is not None:
            return (
                self._finish(event, "recovered", "adopted GitCode mirror after in-flight create")
                if finish
                else "recovered"
            )
        # Disk checkpoint before POST so an OOM/CrashLoop retry can adopt
        # instead of opening a second GitCode issue.
        self._state.mark_reverse_create_inflight(
            event.github_repo, event.github_issue_number
        )
        self._state.save()
        raw_labels = list(event.labels) if event.labels is not None else None
        labels, issue_type, priority = gitcode_issue_fields_from_github(
            labels=raw_labels, issue_type=event.issue_type
        )
        labels = _labels_to_write(event, labels)
        initial_body = self._render_body(event, gitcode_repo)
        try:
            created = self._gitcode_client.create_issue(
                gitcode_repo,
                event.title,
                initial_body,
                issue_type=issue_type,
                priority=priority,
            )
        except Exception as exc:
            # Happy-path creates do not list the repo (quota). Scan only when
            # this POST may already have written an unmapped mirror, and only
            # once per attempt: the pre-POST scan above is recent enough.
            if create_may_have_written(exc):
                if (
                    not scanned
                    and self._adopt_existing_gitcode_mirror(event, gitcode_repo) is not None
                ):
                    return (
                        self._finish(
                            event, "recovered", "adopted GitCode mirror after lost create"
                        )
                        if finish
                        else "recovered"
                    )
                # A miss is not proof: GitCode may answer the list from an index
                # that does not show the issue this POST just wrote. Keep the
                # mark so the retry scans again instead of creating a duplicate.
                raise
            # Nothing was written (connect failure, quota, 4xx): drop the mark
            # so retries go straight to the POST without spending list quota.
            self._clear_create_inflight(event)
            raise
        try:
            gitcode_number = int(created["number"])
        except (KeyError, TypeError, ValueError) as exc:
            # The issue exists on GitCode even though we cannot read its number;
            # find it instead of retrying into another duplicate.
            if self._adopt_existing_gitcode_mirror(event, gitcode_repo) is not None:
                return (
                    self._finish(
                        event, "recovered", "adopted GitCode mirror after unparsable create"
                    )
                    if finish
                    else "recovered"
                )
            raise ValueError("GitCode create response missing issue number") from exc
        mapping = IssueMapping(
            gitcode_repo=gitcode_repo,
            gitcode_issue_number=gitcode_number,
            gitcode_issue_id=str(created.get("id") or ""),
            github_repo=event.github_repo,
            github_issue_number=event.github_issue_number,
        )
        # Persist identity before the local body rewrite / fingerprint work,
        # which can raise on its own. GitCode-side duplicates are guarded by
        # _adopt_existing_gitcode_mirror, not by this ordering.
        self._state.put_issue(mapping)
        self._state.save()
        user_body = self._gitcode_user_body(event.body, event.github_repo)
        # Stamp field_hash + field_write_at *before* label/type enrichment.
        # GitCode fires IssueUpdated with default type (e.g. Experience-Feedback)
        # as soon as the issue exists; that webhook must hit the storm window
        # instead of wiping GitHub labels/type (see jiuwenswarm#3052).
        intended_field_hash = issue_field_fingerprint(
            labels=labels, priority=priority, issue_type=issue_type
        )
        self._state.set_issue_sync_meta(
            gitcode_repo,
            gitcode_number,
            body_hash=hash_user_body(user_body),
            last_write_source="gitcode",
            last_write_at=datetime.now(timezone.utc).isoformat(),
            field_hash=intended_field_hash,
            github_body_hash=hash_user_body(event.body),
            gitcode_body_hash=hash_user_body(user_body),
            title_hash=hash_title(event.title),
        )
        # Checkpoint: GitCode issue already exists; survive crash before _finish.
        self._state.save()

        self._gitcode_client.update_issue(
            gitcode_repo,
            gitcode_number,
            body=self._render_body(event, gitcode_repo, mapping, user_body=user_body),
        )

        # Labels first: this PUT replaces the whole GitCode set, so every extra
        # round trip before it widens the window in which their SIG bot can add
        # a label we would then delete. Type/priority costs 1-3 calls
        # (type catalog + issue detail) and does not need to precede it — the
        # forward storm-window hatch adds labels and strips priority/*, so a
        # still-default severity in that echo can no longer reach GitHub.
        labels = self._ensure_labels(gitcode_repo, labels)
        try:
            if labels is not None:
                self._gitcode_client.update_issue(
                    gitcode_repo, gitcode_number, labels=labels
                )
        except Exception as exc:  # noqa: BLE001 - create itself already succeeded
            log(
                "bot3",
                f"reverse issue label enrichment failed "
                f"{gitcode_repo}#{gitcode_number}: {exc}",
            )
        self._apply_type_priority_best_effort(
            gitcode_repo, gitcode_number, issue_type=issue_type, priority=priority
        )
        self._state.set_issue_field_hash(
            gitcode_repo,
            gitcode_number,
            issue_field_fingerprint(
                labels=labels, priority=priority, issue_type=issue_type
            ),
            touch_reverse_write=True,
        )
        self._state.save()
        if (event.state or "").lower() == "closed":
            try:
                self._gitcode_client.update_issue(
                    gitcode_repo, gitcode_number, state="closed"
                )
                self._state.set_issue_closed(
                    gitcode_repo, gitcode_number, closed=True
                )
            except Exception as exc:  # noqa: BLE001 - create itself already succeeded
                log(
                    "bot3",
                    f"reverse issue close after create failed "
                    f"{gitcode_repo}#{gitcode_number}: {exc}",
                )
        return (
            self._finish(event, "created", "created GitCode issue")
            if finish
            else "created"
        )

    def _apply_type_priority_best_effort(
        self,
        repo: str,
        number: int,
        *,
        issue_type: str | None,
        priority: str | int | None,
    ) -> None:
        """Best-effort GitCode priority/type write (resolves type title → id)."""
        if issue_type is None and priority is None:
            return
        try:
            self._gitcode_client.update_issue(
                repo, number, issue_type=issue_type, priority=priority
            )
        except (LookupError, RuntimeError) as exc:
            log(
                "bot3",
                f"reverse issue type skipped {repo}#{number}: {exc}",
            )
        except Exception as exc:  # noqa: BLE001 - optional fields
            log(
                "bot3",
                f"reverse issue type/priority update failed {repo}#{number} "
                f"issue_type={issue_type!r} priority={priority!r}: {exc}",
            )

    def _ensure_labels(self, repo: str, labels: list[str] | None) -> list[str] | None:
        if labels is None:
            return None
        # Best-effort create; always return the intended names so replace can
        # still attach labels that already exist when create returns an error.
        for label in labels:
            try:
                self._gitcode_client.ensure_label(repo, label)
            except Exception as exc:  # noqa: BLE001 - labels are best-effort
                log("bot3", f"reverse label create failed {repo} label={label!r}: {exc}")
        return list(labels)

    def _gitcode_user_body(self, body: str, github_repo: str) -> str:
        return self._rewriter.github_to_gitcode(
            normalize_user_body(body), github_repo=github_repo
        )

    def _render_body(
        self,
        event: GitHubIssueEvent,
        gitcode_repo: str,
        mapping: IssueMapping | None = None,
        *,
        user_body: str | None = None,
    ) -> str:
        body = (
            user_body
            if user_body is not None
            else self._gitcode_user_body(event.body, event.github_repo)
        )
        return format_gitcode_issue_body(
            body=body,
            github_repo=event.github_repo,
            github_issue_number=event.github_issue_number,
            gitcode_repo=gitcode_repo,
            gitcode_issue_id=mapping.gitcode_issue_id if mapping else "",
            gitcode_issue_number=mapping.gitcode_issue_number if mapping else 0,
            gitcode_issue_url="",
            github_author=event.actor_login,
        )

    def _render_comment_body(
        self,
        event: GitHubCommentEvent,
        parent: IssueMapping | None,
        mapping: CommentMapping | None = None,
        *,
        user_body: str | None = None,
    ) -> str:
        body = (
            user_body
            if user_body is not None
            else self._gitcode_user_body(event.comment_body, event.github_repo)
        )
        return format_gitcode_comment_body(
            body=body,
            github_repo=event.github_repo,
            github_issue_number=event.github_issue_number,
            github_comment_id=str(event.github_comment_id),
            gitcode_repo=(parent or mapping).gitcode_repo,
            gitcode_issue_number=(parent or mapping).gitcode_issue_number,
            gitcode_comment_id=mapping.gitcode_comment_id if mapping else "",
            gitcode_comment_url="",
            github_author=event.actor_login,
        )

    def _finish(self, event: GitHubIssueEvent, action: str, message: str) -> str:
        # Unmapped repos must not consume the delivery id when prod/studio share
        # state but only one maps the repository.
        if event.delivery_id and message != "unmapped GitHub repository":
            self._state.mark_delivery(event.delivery_id)
        self._state.save_if_dirty()
        log(
            "bot3",
            f"action={action} event={type(event).__name__} "
            f"github_repo={event.github_repo} github_issue={event.github_issue_number} "
            f"{message}",
            verbose=action == "skipped",
        )
        return action
