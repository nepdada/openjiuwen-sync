"""GitCode open-PR webhook event models for Bot4."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

# Actions that may create/update a GitHub PR. Merged/closed are ignored for sync.
SUPPORTED_ACTIONS = frozenset(
    {
        "open",
        "opened",
        "reopen",
        "reopened",
        "update",
        "updated",
        "synchronize",
        "edit",
        "edited",
        "label",
        "labeled",
        "unlabel",
        "unlabeled",
    }
)


@dataclass(frozen=True)
class OpenPrEvent:
    delivery_id: str
    action: str
    gitcode_owner: str
    gitcode_repo: str
    merge_request_id: int
    state: str
    source_branch: str
    target_branch: str
    head_sha: str
    title: str
    description: str
    labels: tuple[str, ...]
    pr_lookup_numbers: tuple[int, ...] = ()

    @property
    def gitcode_repo_full(self) -> str:
        return f"{self.gitcode_owner}/{self.gitcode_repo}"

    @property
    def state_key(self) -> str:
        return f"{self.gitcode_repo_full}#{self.merge_request_id}"


def _repo_from_payload(payload: dict[str, Any]) -> tuple[str, str]:
    repository = payload.get("repository") or {}
    if repository.get("full_name"):
        owner, repo = str(repository["full_name"]).split("/", 1)
        return owner, repo

    project = payload.get("project") or {}
    path = project.get("path_with_namespace") or project.get("full_name")
    if path:
        owner, repo = str(path).split("/", 1)
        return owner, repo

    owner = (
        repository.get("owner", {}).get("login")
        or project.get("namespace")
        or project.get("owner", {}).get("username")
        or ""
    )
    repo = repository.get("name") or project.get("name") or ""
    if owner and repo:
        return str(owner), str(repo)
    raise ValueError("unable to resolve gitcode repository from webhook payload")


def _mr_lookup_numbers(*sources: dict[str, Any]) -> tuple[int, ...]:
    seen: set[int] = set()
    numbers: list[int] = []
    for attrs in sources:
        if not isinstance(attrs, dict):
            continue
        for key in ("iid", "number", "id"):
            value = attrs.get(key)
            if value is None:
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number in seen:
                continue
            seen.add(number)
            numbers.append(number)
    if not numbers:
        raise ValueError("merge_request_id missing from webhook payload")
    return tuple(numbers)


def _labels_from_payload(payload: dict[str, Any], attrs: dict[str, Any]) -> tuple[str, ...]:
    names: list[str] = []
    for source in (attrs.get("labels"), payload.get("labels")):
        if not isinstance(source, list):
            continue
        for item in source:
            if isinstance(item, str):
                name = item.strip()
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("title") or "").strip()
            else:
                name = str(getattr(item, "name", None) or getattr(item, "title", None) or "").strip()
            if name and name not in names:
                names.append(name)
    return tuple(names)


def _source_branch(attrs: dict[str, Any]) -> str:
    branch = attrs.get("source_branch")
    if branch:
        text = str(branch).strip()
        if ":" in text:
            return text.rsplit(":", 1)[-1].strip()
        return text
    head = attrs.get("head") or {}
    if isinstance(head, dict) and head.get("ref"):
        return str(head["ref"]).strip()
    return ""


def _target_branch(attrs: dict[str, Any]) -> str:
    branch = attrs.get("target_branch") or (attrs.get("base") or {}).get("ref")
    return str(branch or "").strip()


def _head_sha(attrs: dict[str, Any]) -> str:
    head = attrs.get("head") or {}
    if isinstance(head, dict):
        sha = head.get("sha") or (head.get("commit") or {}).get("sha")
        if sha:
            return str(sha).strip()
    for key in ("last_commit", "sha", "head_sha"):
        value = attrs.get(key)
        if isinstance(value, dict):
            nested = value.get("sha") or value.get("id")
            if nested:
                return str(nested).strip()
        elif value:
            return str(value).strip()
    return ""


def _is_merge_request_payload(payload: dict[str, Any]) -> bool:
    object_kind = str(payload.get("object_kind") or payload.get("event_type") or "").lower()
    if object_kind in {"merge_request", "pull_request"}:
        return True
    for key in ("object_attributes", "pull_request", "merge_request"):
        if isinstance(payload.get(key), dict):
            # Some GitCode deliveries omit object_kind but still carry PR attrs.
            if payload.get("action") or (payload.get(key) or {}).get("action"):
                return True
    return False


def _is_merged_or_closed(attrs: dict[str, Any], action: str) -> bool:
    state = str(attrs.get("state") or "").lower()
    if action in {"merge", "merged", "close", "closed"}:
        return True
    if state in {"merged", "closed"}:
        return True
    if attrs.get("merged") is True or attrs.get("merged_at"):
        return True
    return False


def _merge_attrs(payload: dict[str, Any]) -> dict[str, Any]:
    """GitCode may use object_attributes, pull_request, or merge_request."""
    for key in ("object_attributes", "pull_request", "merge_request"):
        value = payload.get(key)
        if isinstance(value, dict) and value:
            return value
    return {}


def parse_open_pr_event(
    payload: dict[str, Any],
    *,
    headers: Optional[dict[str, str]] = None,
    reason_out: Optional[list[str]] = None,
) -> Optional[OpenPrEvent]:
    """Parse a GitCode MR webhook that may warrant open-PR sync.

    If ``reason_out`` is provided, append a short skip reason when returning None.
    """

    def _skip(reason: str) -> None:
        if reason_out is not None:
            reason_out.append(reason)

    if not isinstance(payload, dict) or not _is_merge_request_payload(payload):
        _skip("not_merge_request_payload")
        return None

    attrs = _merge_attrs(payload)
    if not attrs:
        _skip("missing_object_attributes")
        return None

    action = str(attrs.get("action") or payload.get("action") or "").lower().strip()
    if action and action not in SUPPORTED_ACTIONS:
        _skip(f"unsupported_action:{action}")
        return None

    if _is_merged_or_closed(attrs, action):
        _skip("merged_or_closed")
        return None

    state = str(attrs.get("state") or "opened").lower().strip() or "opened"
    if state in {"closed", "merged"}:
        _skip(f"state:{state}")
        return None

    try:
        owner, repo = _repo_from_payload(payload)
        # Some GitCode deliveries put number only on the top-level payload.
        lookup = _mr_lookup_numbers(attrs, payload)
    except ValueError as exc:
        _skip(str(exc))
        return None

    headers = headers or {}
    delivery_id = (
        headers.get("X-GitCode-Delivery")
        or headers.get("X-Gitlab-Event-UUID")
        or headers.get("X-Request-Id")
        or ""
    )

    description = str(attrs.get("description") or attrs.get("body") or "").strip()
    title = str(attrs.get("title") or "").strip()

    return OpenPrEvent(
        delivery_id=str(delivery_id),
        action=action or "update",
        gitcode_owner=owner,
        gitcode_repo=repo,
        merge_request_id=lookup[0],
        state=state,
        source_branch=_source_branch(attrs),
        target_branch=_target_branch(attrs),
        head_sha=_head_sha(attrs),
        title=title,
        description=description,
        labels=_labels_from_payload(payload, attrs),
        pr_lookup_numbers=lookup,
    )
