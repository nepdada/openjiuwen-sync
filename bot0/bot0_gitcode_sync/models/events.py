"""GitCode merge webhook event models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from shared.utils.sha import normalize_sha


@dataclass(frozen=True)
class MergeEvent:
    delivery_id: str
    gitcode_owner: str
    gitcode_repo: str
    merge_request_id: int
    target_branch: str
    merge_commit_sha: str
    source_branch: str = ""
    pr_description: str = ""
    pr_lookup_numbers: tuple[int, ...] = ()

    @property
    def gitcode_repo_full(self) -> str:
        return f"{self.gitcode_owner}/{self.gitcode_repo}"

    @property
    def dedup_key(self) -> str:
        return (
            f"{self.gitcode_repo_full}:{self.merge_request_id}:"
            f"{normalize_sha(self.merge_commit_sha)}"
        )


ZERO_GIT_SHA = "0" * 40


@dataclass(frozen=True)
class BranchPushEvent:
    """GitCode Push Hook for branch create/delete only (not tip updates)."""

    delivery_id: str
    gitcode_owner: str
    gitcode_repo: str
    branch: str
    action: str  # "create" | "delete"
    commit_sha: str  # tip SHA for create; previous tip for delete

    @property
    def gitcode_repo_full(self) -> str:
        return f"{self.gitcode_owner}/{self.gitcode_repo}"

    @property
    def dedup_key(self) -> str:
        # Action-only (no tip SHA): delete→recreate same commit must re-sync.
        # Opposite action clears this key on success (see handle_branch_push).
        return f"push:{self.gitcode_repo_full}:{self.branch}:{self.action}"

    def opposite_dedup_key(self) -> str:
        other = "delete" if self.action == "create" else "create"
        return f"push:{self.gitcode_repo_full}:{self.branch}:{other}"


def _is_zero_sha(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return set(text) == {"0"}


def _branch_from_push_payload(payload: dict[str, Any]) -> str:
    branch = str(payload.get("git_branch") or "").strip()
    if branch:
        return branch
    ref = str(payload.get("ref") or "").strip()
    if ref.startswith("refs/heads/"):
        return ref[len("refs/heads/") :]
    return ""


def _is_push_payload(payload: dict[str, Any]) -> bool:
    kind = str(payload.get("object_kind") or payload.get("event_name") or "").lower()
    return kind == "push"


def parse_push_branch_event(
    payload: dict[str, Any],
    *,
    delivery_id: str = "",
) -> Optional[BranchPushEvent]:
    """Return create/delete branch events; ignore tip pushes, tags, default branch."""
    if not _is_push_payload(payload):
        return None

    ref = str(payload.get("ref") or "").strip()
    if not ref.startswith("refs/heads/"):
        return None

    branch = _branch_from_push_payload(payload)
    if not branch:
        return None

    project = payload.get("project") or {}
    default_branch = ""
    if isinstance(project, dict):
        default_branch = str(project.get("default_branch") or "").strip()
    if default_branch and branch == default_branch:
        return None

    before = str(payload.get("before") or "").strip()
    after = str(payload.get("after") or "").strip()
    before_zero = _is_zero_sha(before)
    after_zero = _is_zero_sha(after)

    if before_zero and not after_zero:
        action = "create"
        commit_sha = normalize_sha(after)
    elif after_zero and not before_zero:
        action = "delete"
        commit_sha = normalize_sha(before)
    else:
        # Normal commit push / force tip update — drop early.
        return None

    if not commit_sha:
        return None

    owner, repo = _repo_from_payload(payload)
    delivery = (delivery_id or str(payload.get("uuid") or "")).strip()
    return BranchPushEvent(
        delivery_id=delivery,
        gitcode_owner=owner,
        gitcode_repo=repo,
        branch=branch,
        action=action,
        commit_sha=commit_sha,
    )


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


def _mr_lookup_numbers(attrs: dict[str, Any]) -> tuple[int, ...]:
    """Return PR numbers to try with the API (iid first, then number/id)."""
    seen: set[int] = set()
    numbers: list[int] = []
    for key in ("iid", "number", "id"):
        value = attrs.get(key)
        if value is None:
            continue
        number = int(value)
        if number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    if not numbers:
        raise ValueError("merge_request_id missing from webhook payload")
    return tuple(numbers)


def _mr_id_from_attrs(attrs: dict[str, Any]) -> int:
    return _mr_lookup_numbers(attrs)[0]


def _pr_description_from_attrs(attrs: dict[str, Any]) -> str:
    for key in ("description", "body"):
        value = attrs.get(key)
        if value:
            return str(value).strip()
    return ""


def _commit_sha_from_value(value: Any) -> str:
    """Extract a git SHA from a string or GitCode/GitLab commit object."""
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("sha", "id", "commit_sha", "merge_commit_sha"):
            sub = value.get(key)
            if sub:
                extracted = _commit_sha_from_value(sub)
                if extracted:
                    return extracted
        return ""
    text = str(value).strip()
    if text.startswith("{") and text.endswith("}"):
        return ""
    return normalize_sha(text)


def _merge_sha_from_attrs(attrs: dict[str, Any]) -> str:
    for key in ("merge_commit_sha", "merge_commit_id", "last_commit", "sha"):
        sha = _commit_sha_from_value(attrs.get(key))
        if sha:
            return sha
    raise ValueError("merge_commit_sha missing from webhook payload")


def _target_branch_from_attrs(attrs: dict[str, Any]) -> str:
    branch = attrs.get("target_branch") or attrs.get("base", {}).get("ref")
    if branch:
        return str(branch).strip()
    raise ValueError("target_branch missing from webhook payload")


def _source_branch_from_attrs(attrs: dict[str, Any]) -> str:
    branch = attrs.get("source_branch")
    if branch:
        text = str(branch).strip()
        if ":" in text:
            return text.rsplit(":", 1)[-1].strip()
        return text
    head = attrs.get("head") or {}
    if isinstance(head, dict):
        ref = head.get("ref")
        if ref:
            return str(ref).strip()
    return ""


def _is_merged_event(payload: dict[str, Any]) -> bool:
    """True only for real merge transitions — not updates on already-merged MRs.

    GitCode may re-deliver MR webhooks (link issues, edit description, labels)
    with ``state=merged``. Those must not re-run branch sync / native export.
    Accept explicit merge actions, or close/closed when the MR is already marked
    merged (some platforms encode squash/merge that way).
    """
    object_kind = str(payload.get("object_kind") or payload.get("event_type") or "").lower()
    attrs: dict[str, Any]
    if object_kind in {"merge_request", "pull_request"}:
        raw_attrs = payload.get("object_attributes") or payload.get("pull_request") or {}
        attrs = raw_attrs if isinstance(raw_attrs, dict) else {}
        action = str(attrs.get("action") or payload.get("action") or "").lower()
    else:
        action = str(payload.get("action") or "").lower()
        raw_attrs = (
            payload.get("object_attributes")
            or payload.get("merge_request")
            or payload.get("pull_request")
            or {}
        )
        attrs = raw_attrs if isinstance(raw_attrs, dict) else {}

    if action in {"merge", "merged"}:
        return True

    if action in {"close", "closed"}:
        state = str(attrs.get("state") or "").lower()
        if state == "merged" or attrs.get("merged") is True or attrs.get("merged_at"):
            return True

    return False


def _pull_field(pull: object, *names: str, default: object = None) -> object:
    if isinstance(pull, dict):
        for name in names:
            if name in pull and pull[name] is not None:
                return pull[name]
        return default
    for name in names:
        value = getattr(pull, name, None)
        if value is not None:
            return value
    return default


def is_merged_pull(pull: object) -> bool:
    merged_at = _pull_field(pull, "merged_at")
    merged_flag = _pull_field(pull, "merged")
    if merged_at or merged_flag in {True, 1, "1", "true"}:
        return True
    state = str(_pull_field(pull, "state", default="") or "").strip().lower()
    return state in {"merged", "merge"}


def pull_merged_age_seconds(pull: object, *, now: Optional[datetime] = None) -> Optional[float]:
    """Seconds since ``merged_at``, or None when missing / unparseable."""
    raw = _pull_field(pull, "merged_at")
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if not text:
        return None
    # GitCode uses "+08:00"; webhook fixtures use "Z".
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        merged_at = datetime.fromisoformat(text)
    except ValueError:
        return None
    if merged_at.tzinfo is None:
        merged_at = merged_at.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max(0.0, (current - merged_at.astimezone(timezone.utc)).total_seconds())


def is_pull_merged_within(
    pull: object,
    *,
    max_age_seconds: int,
    now: Optional[datetime] = None,
) -> bool:
    """True when the pull looks merged and ``merged_at`` is within ``max_age_seconds``.

    ``max_age_seconds <= 0`` disables the age check (any merged pull passes).
    Missing ``merged_at`` fails closed for poll safety.
    """
    if not is_merged_pull(pull):
        return False
    if max_age_seconds <= 0:
        return True
    age = pull_merged_age_seconds(pull, now=now)
    if age is None:
        return False
    return age <= float(max_age_seconds)


def _mr_lookup_numbers_from_pull(pull: object) -> tuple[int, ...]:
    seen: set[int] = set()
    numbers: list[int] = []
    for key in ("iid", "number", "id"):
        value = _pull_field(pull, key)
        if value is None:
            continue
        number = int(value)
        if number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    return tuple(numbers)


def _merge_sha_from_pull(pull: object) -> str:
    for key in ("merge_commit_sha", "merge_commit_id", "merge_commit", "last_commit", "sha"):
        sha = _commit_sha_from_value(_pull_field(pull, key))
        if sha:
            return sha
    return ""


def _target_branch_from_pull(pull: object) -> str:
    branch = _pull_field(pull, "target_branch", "base_branch")
    if branch:
        return str(branch).strip()
    base = _pull_field(pull, "base")
    if isinstance(base, dict):
        ref = base.get("ref")
        if ref:
            return str(ref).strip()
    raise ValueError("target_branch missing from gitcode pull")


def _source_branch_from_pull_event(pull: object) -> str:
    branch = _pull_field(pull, "source_branch")
    if branch:
        text = str(branch).strip()
        if ":" in text:
            return text.rsplit(":", 1)[-1].strip()
        return text
    head = _pull_field(pull, "head")
    if isinstance(head, dict):
        ref = head.get("ref")
        if ref:
            return str(ref).strip()
    elif head is not None:
        ref = _pull_field(head, "ref")
        if ref:
            return str(ref).strip()
    return ""


def _pr_description_from_pull(pull: object) -> str:
    for key in ("description", "body"):
        value = _pull_field(pull, key)
        if value:
            return str(value).strip()
    return ""


def merge_event_from_pull(
    pull: object,
    *,
    gitcode_owner: str,
    gitcode_repo: str,
    delivery_id: str = "",
) -> Optional[MergeEvent]:
    """Build a merge event from ``pulls.list`` / ``pulls.get`` JSON or APIObject."""
    if not is_merged_pull(pull):
        return None

    lookup_numbers = _mr_lookup_numbers_from_pull(pull)
    if not lookup_numbers:
        return None

    merge_sha = _merge_sha_from_pull(pull)
    if not merge_sha:
        return None

    return MergeEvent(
        delivery_id=delivery_id,
        gitcode_owner=gitcode_owner,
        gitcode_repo=gitcode_repo,
        merge_request_id=lookup_numbers[0],
        target_branch=_target_branch_from_pull(pull),
        merge_commit_sha=merge_sha,
        source_branch=_source_branch_from_pull_event(pull),
        pr_description=_pr_description_from_pull(pull),
        pr_lookup_numbers=lookup_numbers,
    )


def parse_merge_event(payload: dict[str, Any], *, delivery_id: str = "") -> Optional[MergeEvent]:
    if not _is_merged_event(payload):
        return None

    owner, repo = _repo_from_payload(payload)
    attrs = (
        payload.get("object_attributes")
        or payload.get("pull_request")
        or payload.get("merge_request")
        or payload
    )
    if not isinstance(attrs, dict):
        return None

    return MergeEvent(
        delivery_id=delivery_id,
        gitcode_owner=owner,
        gitcode_repo=repo,
        merge_request_id=_mr_id_from_attrs(attrs),
        target_branch=_target_branch_from_attrs(attrs),
        merge_commit_sha=_merge_sha_from_attrs(attrs),
        source_branch=_source_branch_from_attrs(attrs),
        pr_description=_pr_description_from_attrs(attrs),
        pr_lookup_numbers=_mr_lookup_numbers(attrs),
    )
