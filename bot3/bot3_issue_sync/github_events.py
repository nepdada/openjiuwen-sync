"""Normalize GitHub webhook payloads into Bot3 reverse-sync events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class GitHubIssueEvent:
    github_repo: str
    github_issue_number: int
    title: str
    body: str
    html_url: str
    actor_login: str
    delivery_id: str | None
    # Snapshot of ``issue.labels`` (None if the payload omitted the field).
    # An empty tuple means GitHub currently has no labels; it does not clear
    # GitCode. Add/remove on GitCode uses ``GitHubIssueLabeled.changed_label``.
    labels: tuple[str, ...] | None
    issue_type: str | None
    state: str
    is_pull_request: bool = False


@dataclass(frozen=True)
class GitHubIssueOpened(GitHubIssueEvent):
    """A GitHub issue was opened."""


@dataclass(frozen=True)
class GitHubIssueEdited(GitHubIssueEvent):
    """A GitHub issue title or body was edited."""


@dataclass(frozen=True)
class GitHubIssueClosed(GitHubIssueEvent):
    """A GitHub issue was closed."""


@dataclass(frozen=True)
class GitHubIssueReopened(GitHubIssueEvent):
    """A GitHub issue was reopened."""


@dataclass(frozen=True)
class GitHubIssueLabeled(GitHubIssueEvent):
    """A GitHub issue label was added or removed."""

    # The single name from payload ``label``; None if the hook omitted it.
    changed_label: str | None = None
    # True for ``unlabeled``; False for ``labeled``.
    removed: bool = False


@dataclass(frozen=True)
class GitHubIssueTyped(GitHubIssueEvent):
    """A GitHub issue type was set (``typed``) or cleared (``untyped``)."""


@dataclass(frozen=True, kw_only=True)
class GitHubCommentEvent(GitHubIssueEvent):
    github_comment_id: int
    comment_body: str
    comment_html_url: str


@dataclass(frozen=True)
class GitHubCommentCreated(GitHubCommentEvent):
    """A GitHub issue comment was created."""


@dataclass(frozen=True)
class GitHubCommentEdited(GitHubCommentEvent):
    """A GitHub issue comment was edited."""


@dataclass(frozen=True)
class GitHubCommentDeleted(GitHubCommentEvent):
    """A GitHub issue comment was deleted."""


Event = (
    GitHubIssueOpened
    | GitHubIssueEdited
    | GitHubIssueClosed
    | GitHubIssueReopened
    | GitHubIssueLabeled
    | GitHubIssueTyped
    | GitHubCommentCreated
    | GitHubCommentEdited
    | GitHubCommentDeleted
)


def parse_github_webhook(
    event_name: str,
    payload: Mapping[str, Any],
    headers: Mapping[str, str] | None = None,
) -> Event | None:
    """Return a normalized event, or ``None`` for skipped/unsupported payloads."""
    try:
        if not isinstance(payload, Mapping):
            return None

        resolved_event = _string(event_name).lower() or _header_event_name(headers)
        if not resolved_event:
            return None

        issue = payload.get("issue")
        if not isinstance(issue, Mapping):
            return None
        if isinstance(issue.get("pull_request"), Mapping):
            return None

        repository = payload.get("repository")
        if not isinstance(repository, Mapping):
            return None
        github_repo = _string(repository.get("full_name")).strip()
        if not github_repo:
            return None

        github_issue_number = _positive_int(issue.get("number"))
        if github_issue_number is None:
            return None

        action = _string(payload.get("action")).lower()
        common = {
            "github_repo": github_repo,
            "github_issue_number": github_issue_number,
            "title": _string(issue.get("title")),
            "body": _string(issue.get("body")),
            "html_url": _string(issue.get("html_url")),
            "actor_login": _actor_login(payload),
            "delivery_id": _delivery_id(headers),
            "labels": _labels(issue),
            "issue_type": _issue_type(issue),
            "state": _string(issue.get("state")).lower() or "open",
            "is_pull_request": False,
        }

        if resolved_event == "issue_comment":
            return _parse_comment_event(action, payload, common)

        if resolved_event != "issues":
            return None

        event_type = _issue_event_type(action)
        if event_type is None:
            return None
        if event_type is GitHubIssueLabeled:
            return event_type(
                **common,
                changed_label=_changed_label_name(payload),
                removed=action == "unlabeled",
            )
        return event_type(**common)
    except (AttributeError, TypeError, ValueError):
        return None


def _parse_comment_event(
    action: str,
    payload: Mapping[str, Any],
    common: dict[str, Any],
) -> GitHubCommentEvent | None:
    comment = payload.get("comment")
    if not isinstance(comment, Mapping):
        return None
    github_comment_id = _positive_int(comment.get("id"))
    if github_comment_id is None:
        return None

    event_type = {
        "created": GitHubCommentCreated,
        "edited": GitHubCommentEdited,
        "deleted": GitHubCommentDeleted,
    }.get(action)
    if event_type is None:
        return None

    return event_type(
        **common,
        github_comment_id=github_comment_id,
        comment_body=_string(comment.get("body")),
        comment_html_url=_string(comment.get("html_url")),
    )


def _issue_event_type(action: str) -> type[GitHubIssueEvent] | None:
    return {
        "opened": GitHubIssueOpened,
        "edited": GitHubIssueEdited,
        "closed": GitHubIssueClosed,
        "reopened": GitHubIssueReopened,
        "labeled": GitHubIssueLabeled,
        "unlabeled": GitHubIssueLabeled,
        "typed": GitHubIssueTyped,
        "untyped": GitHubIssueTyped,
    }.get(action)


def _header_event_name(headers: Mapping[str, str] | None) -> str:
    if not headers:
        return ""
    normalized = {str(key).lower(): value for key, value in headers.items()}
    return _string(normalized.get("x-github-event")).lower()


def _delivery_id(headers: Mapping[str, str] | None) -> str | None:
    if not headers:
        return None
    normalized = {str(key).lower(): value for key, value in headers.items()}
    value = _string(normalized.get("x-github-delivery"))
    return value or None


def _actor_login(payload: Mapping[str, Any]) -> str:
    sender = payload.get("sender")
    if isinstance(sender, Mapping):
        login = _string(sender.get("login")).strip()
        if login:
            return login
    return ""


def _labels(issue: Mapping[str, Any]) -> tuple[str, ...] | None:
    if "labels" not in issue:
        return None
    raw = issue.get("labels")
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        return ()
    names: list[str] = []
    for item in raw:
        if isinstance(item, Mapping):
            name = _string(item.get("name")).strip()
        elif isinstance(item, str):
            name = item.strip()
        else:
            continue
        if name:
            names.append(name)
    return tuple(names)


def _changed_label_name(payload: Mapping[str, Any]) -> str | None:
    """The one label this ``labeled`` / ``unlabeled`` hook added or removed."""
    raw = payload.get("label")
    if isinstance(raw, Mapping):
        name = _string(raw.get("name")).strip()
        return name or None
    if isinstance(raw, str):
        name = raw.strip()
        return name or None
    return None


def _issue_type(issue: Mapping[str, Any]) -> str | None:
    value = issue.get("type")
    if isinstance(value, Mapping):
        text = _string(value.get("name")).strip()
        return text or None
    text = _string(value).strip()
    return text or None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
