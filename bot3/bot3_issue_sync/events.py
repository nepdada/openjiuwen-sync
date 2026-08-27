"""Normalize GitCode webhook payloads into Bot3 processor events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .filters import is_confidential_visibility, is_security_hole_flag


@dataclass(frozen=True)
class IssueEvent:
    gitcode_repo: str
    gitcode_issue_number: int
    gitcode_issue_id: str
    title: str
    body: str
    html_url: str
    delivery_id: str | None
    # None means the webhook carried no field data (leave GitHub untouched);
    # an empty tuple means "GitCode has no labels" (clear on GitHub).
    labels: tuple[str, ...] | None = None
    priority: str | None = None
    issue_type: str | None = None
    # None = webhook omitted the field; True/False when present.
    security_hole: bool | None = None
    gitcode_author: str | None = None
    gitcode_closed: bool = False
    # Keys of the webhook's ``changes`` object: what this edit actually touched.
    # The top-level field snapshot is sent on every update and can be stale, so
    # this is the only reliable signal. Empty when the hook carried no changes.
    changed_fields: frozenset[str] = frozenset()


@dataclass(frozen=True)
class IssueOpened(IssueEvent):
    """A GitCode issue was created."""


@dataclass(frozen=True)
class IssueUpdated(IssueEvent):
    """A GitCode issue was edited."""


@dataclass(frozen=True)
class IssueClosed(IssueEvent):
    """A GitCode issue was closed."""


@dataclass(frozen=True)
class IssueReopened(IssueEvent):
    """A GitCode issue was reopened."""


@dataclass(frozen=True, kw_only=True)
class IssueCommentEvent(IssueEvent):
    gitcode_comment_id: str
    comment_body: str
    comment_html_url: str
    gitcode_comment_author: str | None = None


@dataclass(frozen=True)
class IssueCommentCreated(IssueCommentEvent):
    """A GitCode issue comment was created."""


@dataclass(frozen=True)
class IssueCommentUpdated(IssueCommentEvent):
    """A GitCode issue comment was edited."""


@dataclass(frozen=True)
class IssueCommentDeleted(IssueCommentEvent):
    """A GitCode issue comment was deleted."""


def parse_gitcode_webhook(
    payload: dict[str, Any], *, headers: dict[str, str] | None = None
) -> IssueEvent | IssueCommentEvent | None:
    """Return a normalized event, or ``None`` for malformed/unsupported payloads."""
    try:
        if not isinstance(payload, Mapping):
            return None

        object_kind_raw = _string(payload.get("object_kind") or "").lower()
        event_type_raw = _string(payload.get("event_type") or "").lower()
        # Do not use confidential_* event_type as object_kind — those are still
        # issue/note hooks (X-GitCode-Event: Confidential Issue/Note Hook).
        if object_kind_raw:
            object_kind = object_kind_raw
        elif event_type_raw in {"confidential_issue", "issue"}:
            object_kind = "issue"
        elif event_type_raw in {"confidential_note", "note"}:
            object_kind = "note"
        else:
            object_kind = event_type_raw
        attrs = _first_mapping(payload, "object_attributes")
        issue = _first_mapping(payload, "issue") or (
            attrs if object_kind in {"", "issue"} and attrs is not None else None
        )
        # GitLab/GitCode note hooks nest the comment in object_attributes and the
        # parent issue under ``issue``.
        comment = _first_mapping(payload, "comment", "note")
        if comment is None and object_kind == "note" and attrs is not None:
            comment = attrs
        if comment is None and attrs is not None:
            noteable = _string(attrs.get("noteable_type")).lower()
            if noteable == "issue" or attrs.get("note") is not None:
                comment = attrs

        is_comment = comment is not None or _has_any(
            payload, "comment_id", "note_id", "comment_body", "note_body"
        )
        if object_kind == "note":
            is_comment = True

        # GitLab/GitCode use object_kind=note for Issue, MR, and Commit notes.
        # Bot3 only mirrors Issue comments.
        noteable = _string(
            (attrs or {}).get("noteable_type")
            or ((comment or {}).get("noteable_type") if comment else "")
        ).lower()
        if is_comment and noteable and noteable != "issue":
            return None

        action = _action(payload, attrs)
        if not action and is_comment:
            # Some note hooks omit action; treat as create.
            action = "create"
        if not action:
            return None

        event_type = _event_type(action, is_comment)
        if event_type is None:
            return None

        # GitCode Note hooks include both objects, but only ``project`` carries
        # path_with_namespace; ``repository`` commonly contains just ``name``.
        repository = _first_mapping(payload, "project", "repository", "repo")
        repo = _repo_name(repository, payload)
        parent_issue = issue
        if is_comment and parent_issue is None:
            parent_issue = _first_mapping(payload, "issue")
        number = _issue_number(parent_issue, payload)
        if not repo or number is None:
            return None

        issue_id = _string(_first_value(parent_issue, payload, "id", "issue_id"))
        title = _string(
            _first_value(parent_issue, payload, "title", "issue_title", "subject")
        )
        body = _string(
            _first_value(
                parent_issue, payload, "body", "issue_body", "description"
            )
        )
        html_url = _string(
            _first_value(parent_issue, payload, "html_url", "issue_html_url", "url")
        )
        common = {
            "gitcode_repo": repo,
            "gitcode_issue_number": number,
            "gitcode_issue_id": issue_id,
            "title": title,
            "body": body,
            "html_url": html_url,
            "delivery_id": _delivery_id(headers, payload),
            # Issue attribution is always the issue's ORIGINAL author, never the
            # webhook actor (who may just be editing labels/category).
            "gitcode_author": _extract_issue_author(attrs, parent_issue),
        }

        if not is_comment:
            extend = _first_mapping(payload, "extend_attributes")
            changes = _changes_current(payload)
            common["labels"] = _labels(payload)
            common["priority"] = _extract_priority(
                attrs, extend, parent_issue, changes, payload
            )
            common["issue_type"] = _extract_issue_type(
                attrs, extend, parent_issue, changes, payload
            )
            common["security_hole"] = _extract_security_hole(
                attrs, extend, parent_issue, changes, payload
            )
            common["gitcode_closed"] = _extract_gitcode_closed(
                action, attrs, extend, parent_issue, changes, payload
            )
            common["changed_fields"] = _changed_keys(payload)
            return event_type(**common)

        # Comment events: pull parent type/hole so halt-sync can run without a
        # mandatory API fetch when the webhook already carries the signal.
        common["issue_type"] = _extract_issue_type(attrs, parent_issue, payload)
        common["security_hole"] = _extract_security_hole(attrs, parent_issue, payload)
        comment_id = _string(
            _first_value(comment, payload, "id", "comment_id", "note_id")
        )
        if not comment_id:
            return None
        return event_type(
            **common,
            gitcode_comment_id=comment_id,
            gitcode_comment_author=_extract_comment_author(payload, comment),
            comment_body=_string(
                _first_value(
                    comment, payload, "body", "note", "comment_body", "note_body"
                )
            ),
            comment_html_url=_string(
                _first_value(
                    comment,
                    payload,
                    "html_url",
                    "comment_html_url",
                    "note_html_url",
                    "url",
                )
            ),
        )
    except (AttributeError, TypeError, ValueError):
        return None


def _action(
    payload: Mapping[str, Any], attrs: Mapping[str, Any] | None = None
) -> str:
    # GitCode/GitLab put action under object_attributes; GitHub-style uses top-level.
    for source in (attrs, payload):
        if source is None:
            continue
        value = _first_value(None, source, "action", "event_action")
        text = _string(value).lower().replace("-", "_").replace(" ", "_")
        if text and text not in {"issue", "note", "merge_request", "pull_request"}:
            return text
    # Fall back to top-level event name only if it looks like an action verb.
    value = _first_value(None, payload, "event")
    text = _string(value).lower().replace("-", "_").replace(" ", "_")
    if text in {
        "opened",
        "open",
        "created",
        "create",
        "updated",
        "update",
        "edited",
        "closed",
        "close",
        "reopened",
        "reopen",
    }:
        return text
    return ""


def _event_type(action: str, is_comment: bool) -> type[IssueEvent] | None:
    if is_comment:
        if action in {
            "created",
            "create",
            "comment_created",
            "comment_create",
            "note_created",
            "note_create",
        }:
            return IssueCommentCreated
        if action in {
            "updated",
            "update",
            "edited",
            "comment_updated",
            "comment_update",
            "comment_edited",
            "note_updated",
            "note_update",
            "note_edited",
        }:
            return IssueCommentUpdated
        if action in {
            "deleted",
            "delete",
            "destroy",
            "comment_deleted",
            "comment_delete",
            "note_deleted",
            "note_delete",
            "note_destroy",
        }:
            return IssueCommentDeleted
        return None

    return {
        "opened": IssueOpened,
        "open": IssueOpened,
        "created": IssueOpened,
        "create": IssueOpened,
        "updated": IssueUpdated,
        "update": IssueUpdated,
        "edited": IssueUpdated,
        "closed": IssueClosed,
        "close": IssueClosed,
        "reopened": IssueReopened,
        "reopen": IssueReopened,
    }.get(action)


def _first_mapping(
    payload: Mapping[str, Any], *keys: str
) -> Mapping[str, Any] | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, Mapping):
            return value
    return None


def _first_value(
    nested: Mapping[str, Any] | None,
    payload: Mapping[str, Any],
    *keys: str,
) -> Any:
    for source in (nested, payload):
        if source is None:
            continue
        for key in keys:
            value = source.get(key)
            if value is not None:
                return value
    return None


def _has_any(payload: Mapping[str, Any], *keys: str) -> bool:
    return any(payload.get(key) is not None for key in keys)


def _labels(payload: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Return the label names, or None when the payload has no labels field."""
    raw = payload.get("labels")
    if raw is None:
        attrs = payload.get("object_attributes")
        if isinstance(attrs, Mapping):
            raw = attrs.get("labels")
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        return None
    names: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, Mapping):
            name = _string(item.get("title") or item.get("name")).strip()
        else:
            continue
        if name:
            names.append(name)
    return tuple(names)


def _extract_issue_author(
    attrs: Mapping[str, Any] | None,
    parent_issue: Mapping[str, Any] | None,
) -> str | None:
    """Original issue author, taken only from the issue object (not the actor).

    For issue events ``attrs`` (object_attributes) is the issue; for note events
    the parent issue is under ``issue``. The top-level ``user`` is the webhook
    actor (e.g. someone editing labels) and must never be used here.
    """
    for source in (attrs, parent_issue):
        author = _author_login(source)
        if author:
            return author
    return None


def _extract_comment_author(
    payload: Mapping[str, Any],
    comment: Mapping[str, Any] | None,
) -> str | None:
    """Comment author: the note's own user, else the webhook actor."""
    for source in (comment, payload):
        author = _author_login(source)
        if author:
            return author
    return None


def _author_login(source: Mapping[str, Any] | None) -> str | None:
    if not isinstance(source, Mapping):
        return None
    for key in ("author", "creator", "created_by", "user"):
        value = source.get(key)
        if isinstance(value, Mapping):
            login = _string(
                value.get("username") or value.get("login") or value.get("name")
            ).strip()
            if login and not login.isdigit():
                return login if login.startswith("@") else f"@{login}"
        else:
            login = _string(value).strip()
            if login and not login.isdigit():
                return login if login.startswith("@") else f"@{login}"
    return None


def _extract_priority(
    *sources: Mapping[str, Any] | None,
) -> str | None:
    # Prefer human-readable titles (priority_detail) over bare numeric codes.
    # GitCode numeric priority values are opaque ids and do not reliably match
    # 0=hint/1=normal/... — 「一般」 has been observed as ``4``.
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in ("priority_detail", "priority", "severity"):
            text = _field_text(source.get(key))
            if text:
                return text
    return None


def _extract_issue_type(
    *sources: Mapping[str, Any] | None,
) -> str | None:
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in (
            "issue_type",
            "issue_type_detail",
            "work_item_type",
            "tracker",
            "category",
        ):
            text = _field_text(source.get(key))
            if text and text.lower() not in {
                "issue",
                "note",
                "merge_request",
                "pull_request",
            }:
                return text
    return None


def _extract_security_hole(
    *sources: Mapping[str, Any] | None,
) -> bool | None:
    """Return True/False when a security/confidential signal is present.

    Recognizes:
    - ``confidential: true/false`` on Confidential Issue/Note hooks
    - ``event_type`` of ``confidential_issue`` / ``confidential_note``
    - ``security_hole`` form/API flags
    - ``visibility_reason`` / ``visibility`` of confidential/private (REST GET)
    """
    seen_explicit = False
    explicit_true = False
    explicit_false = False
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        event_type = _string(source.get("event_type")).lower()
        if event_type in {"confidential_issue", "confidential_note"}:
            seen_explicit = True
            explicit_true = True
        if "confidential" in source:
            seen_explicit = True
            conf = source.get("confidential")
            if conf is True or is_security_hole_flag(conf):
                explicit_true = True
            elif conf is False:
                explicit_false = True
        if "security_hole" in source:
            seen_explicit = True
            if is_security_hole_flag(source.get("security_hole")):
                explicit_true = True
            else:
                explicit_false = True
        for key in ("visibility_reason", "visibility"):
            if key not in source:
                continue
            seen_explicit = True
            if is_confidential_visibility(source.get(key)):
                explicit_true = True
            elif str(source.get(key) or "").strip().lower() == "public":
                explicit_false = True
    if not seen_explicit:
        return None
    if explicit_true:
        return True
    if explicit_false:
        return False
    return None


def _extract_gitcode_closed(
    action: str,
    *sources: Mapping[str, Any] | None,
) -> bool:
    if action in {"closed", "close"}:
        return True
    if action in {"reopened", "reopen", "opened", "open", "created", "create"}:
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            state = _string(source.get("state")).lower()
            if state in {"closed", "close"}:
                return True
        return False
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        state = _string(source.get("state")).lower()
        if state in {"closed", "close"}:
            return True
        if state in {"opened", "open", "reopened", "reopen"}:
            return False
    return False


def _changed_keys(payload: Mapping[str, Any]) -> frozenset[str]:
    """Names of the fields this webhook reports as changed, lowercased."""
    changes = payload.get("changes")
    if not isinstance(changes, Mapping):
        return frozenset()
    return frozenset(
        key.strip().lower() for key in changes if isinstance(key, str) and key.strip()
    )


def _changes_current(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten GitLab/GitCode ``changes.*.current`` into a simple mapping."""
    changes = payload.get("changes")
    if not isinstance(changes, Mapping):
        return {}
    flattened: dict[str, Any] = {}
    for key, change in changes.items():
        if not isinstance(key, str):
            continue
        if isinstance(change, Mapping):
            if "current" in change:
                flattened[key] = change.get("current")
            elif "to" in change:
                flattened[key] = change.get("to")
            else:
                flattened[key] = change
        else:
            flattened[key] = change
    return flattened


def _field_text(value: Any) -> str | None:
    """Normalize flat or nested GitCode field values into a display string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Mapping):
        for key in ("title", "name", "label", "value", "text"):
            text = _field_text(value.get(key))
            if text:
                return text
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == int(value):
            return str(int(value))
        return str(value).strip() or None
    text = str(value).strip()
    return text or None


def _repo_name(repository: Mapping[str, Any] | None, payload: Mapping[str, Any]) -> str:
    value = _first_value(
        repository,
        payload,
        "full_name",
        "path_with_namespace",
        "full_path",
        "gitcode_repo",
        "repo",
        "repository_full_name",
    )
    if isinstance(value, Mapping):
        value = None
    if value is None and repository is not None:
        owner = _string(
            _first_value(None, repository, "owner", "namespace", "path")
        )
        if "/" in owner:
            # Some payloads put path_with_namespace pieces in namespace.path
            pass
        name = _string(_first_value(None, repository, "name", "repo_name"))
        if isinstance(repository.get("namespace"), Mapping):
            ns = repository["namespace"]
            owner = _string(ns.get("full_path") or ns.get("path") or owner)
        value = f"{owner}/{name}" if owner and name else None
    return _string(value)


def _issue_number(
    issue: Mapping[str, Any] | None, payload: Mapping[str, Any]
) -> int | None:
    value = _first_value(issue, payload, "number", "issue_number", "iid")
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _delivery_id(
    headers: Mapping[str, str] | None, payload: Mapping[str, Any]
) -> str | None:
    if headers:
        normalized_headers = {str(key).lower(): value for key, value in headers.items()}
        for key in (
            "x-gitcode-delivery",
            "x-request-id",
            "x-gitcode-request-id",
            "x-gitcode-event-id",
        ):
            value = _string(normalized_headers.get(key))
            if value:
                return value
    value = _first_value(
        None, payload, "delivery_id", "request_id", "event_id", "webhook_id"
    )
    return _string(value) or None


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
