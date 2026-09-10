"""Parse GitCode MR API payloads into a stable details object."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from shared.utils.sha import normalize_sha


@dataclass(frozen=True)
class GitCodeMrDetails:
    merge_request_id: int
    title: str
    description: str
    source_branch: str
    target_branch: str
    head_sha: str
    state: str
    labels: tuple[str, ...]
    web_url: str = ""
    # GitCode login of the MR author (``user.login``/``user.username``).
    # Used to pick a per-member GitHub token so the PR author field shows
    # the real contributor instead of the bot account.
    author_login: str = ""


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


def _normalize_branch_ref(branch: str) -> str:
    text = branch.strip()
    if ":" in text:
        return text.rsplit(":", 1)[-1].strip()
    return text


def _labels_from_pull(pull: object) -> tuple[str, ...]:
    raw = _pull_field(pull, "labels", default=[])
    if not isinstance(raw, list):
        return ()
    names: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("title") or "").strip()
        else:
            name = str(getattr(item, "name", None) or getattr(item, "title", None) or "").strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _head_sha_from_pull(pull: object) -> str:
    head = _pull_field(pull, "head")
    if isinstance(head, dict):
        sha = head.get("sha") or (head.get("commit") or {}).get("sha")
        if sha:
            return normalize_sha(str(sha))
    elif head is not None:
        sha = _pull_field(head, "sha")
        if sha:
            return normalize_sha(str(sha))
    sha = _pull_field(pull, "head_sha", "last_commit", "sha")
    if isinstance(sha, dict):
        nested = sha.get("sha") or sha.get("id")
        if nested:
            return normalize_sha(str(nested))
    if sha:
        return normalize_sha(str(sha))
    return ""


def _source_branch_from_pull(pull: object) -> str:
    branch = str(_pull_field(pull, "source_branch", default="") or "").strip()
    if branch:
        return _normalize_branch_ref(branch)
    head = _pull_field(pull, "head")
    if isinstance(head, dict) and head.get("ref"):
        return _normalize_branch_ref(str(head["ref"]))
    if head is not None:
        ref = _pull_field(head, "ref")
        if ref:
            return _normalize_branch_ref(str(ref))
    return ""


def _author_login_from_pull(pull: object) -> str:
    user = _pull_field(pull, "user")
    login = ""
    if isinstance(user, dict):
        login = str(user.get("login") or user.get("username") or "")
    elif user is not None:
        login = str(
            _pull_field(user, "login", "username", default="") or ""
        )
    return login.strip().lower()


def parse_mr_details(
    pull: object,
    *,
    fallback_mr_id: int,
    fallback_title: str = "",
    fallback_description: str = "",
    fallback_source_branch: str = "",
    fallback_target_branch: str = "",
    fallback_head_sha: str = "",
    fallback_labels: Sequence[str] = (),
) -> GitCodeMrDetails:
    lookup_numbers: list[int] = []
    for key in ("iid", "number", "id"):
        value = _pull_field(pull, key)
        if value is not None:
            lookup_numbers.append(int(value))
    mr_id = lookup_numbers[0] if lookup_numbers else fallback_mr_id

    title = str(_pull_field(pull, "title", default="") or "").strip() or fallback_title
    if not title:
        title = f"GitCode MR #{mr_id}"
    description = str(
        _pull_field(pull, "description", "body", default="") or fallback_description or ""
    ).strip()
    source_branch = _source_branch_from_pull(pull) or fallback_source_branch.strip()
    target_branch = str(
        _pull_field(pull, "target_branch", "base_branch", default=fallback_target_branch) or ""
    ).strip() or fallback_target_branch
    head_sha = _head_sha_from_pull(pull) or normalize_sha(fallback_head_sha)
    state = str(_pull_field(pull, "state", default="opened") or "opened").strip().lower()
    labels = _labels_from_pull(pull) or tuple(fallback_labels)
    web_url = str(_pull_field(pull, "web_url", "html_url", default="") or "").strip()

    return GitCodeMrDetails(
        merge_request_id=mr_id,
        title=title,
        description=description,
        source_branch=source_branch,
        target_branch=target_branch,
        head_sha=head_sha,
        state=state,
        labels=labels,
        web_url=web_url,
        author_login=_author_login_from_pull(pull),
    )


def resolve_fetch_spec(mr: GitCodeMrDetails) -> str:
    if mr.head_sha:
        return mr.head_sha
    if mr.source_branch:
        return mr.source_branch
    return ""
